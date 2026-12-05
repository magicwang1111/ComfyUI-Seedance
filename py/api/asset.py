import hashlib
import hmac
import json
import time
from datetime import datetime, timezone
from urllib.parse import quote, urlencode, urlparse

import httpx


DEFAULT_ASSET_BASE_URL = "https://ark.cn-beijing.volcengineapi.com"
DEFAULT_LAS_BASE_URL = "https://operator.las.cn-shanghai.volces.com/api/v1"
DEFAULT_ASSET_REGION = "cn-beijing"
DEFAULT_ASSET_SERVICE = "ark"
DEFAULT_ASSET_VERSION = "2024-01-01"
DEFAULT_ASSET_POLL_INTERVAL = 5.0
DEFAULT_ASSET_TIMEOUT = 60
DEFAULT_ASSET_WAIT_TIMEOUT = 900
ASSET_CREATION_GRACE_PERIOD = 30.0
ACTIVE_ASSET_STATUS = "active"
PROCESSING_ASSET_STATUSES = {"processing", "pending", "queued"}
FAILED_ASSET_STATUSES = {"failed", "error", "rejected"}
DEFAULT_ASSET_GROUP_TYPE = "AIGC"


class AssetAPIError(RuntimeError):
    def __init__(self, message, status_code=None, action=None, response=None):
        super().__init__(message)
        self.status_code = status_code
        self.action = action
        self.response = response


def _get_newly_created_asset(client, asset_id, project_name, deadline):
    # CreateAsset may return before the asset is visible to GetAsset.
    deadline = min(deadline, time.monotonic() + ASSET_CREATION_GRACE_PERIOD)
    while True:
        try:
            return client.get_asset(asset_id, project_name=project_name)
        except AssetAPIError as exc:
            metadata = exc.response.get("ResponseMetadata") if isinstance(exc.response, dict) else None
            error = metadata.get("Error") if isinstance(metadata, dict) else None
            if (
                exc.status_code != 404
                or exc.action != "GetAsset"
                or not isinstance(error, dict)
                or error.get("Code") != "NotFound.asset_id"
            ):
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(client.poll_interval, remaining))


def _clean_required_string(value, field_name):
    normalized = str(value or "").strip()
    if not normalized:
        raise ValueError(f"{field_name} is required.")
    return normalized


def _validate_http_url(value, field_name):
    normalized = _clean_required_string(value, field_name)
    parsed = urlparse(normalized)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"{field_name} must be a valid http or https URL.")
    return normalized


def _normalize_base_url(base_url):
    return str(base_url or DEFAULT_ASSET_BASE_URL).strip().rstrip("/") or DEFAULT_ASSET_BASE_URL


def _hash_sha256(data):
    return hashlib.sha256(data).hexdigest()


def _hmac_sha256(key, content):
    return hmac.new(key, content.encode("utf-8"), hashlib.sha256).digest()


def _signed_key(secret_access_key, date, region, service):
    date_key = _hmac_sha256(secret_access_key.encode("utf-8"), date)
    region_key = _hmac_sha256(date_key, region)
    service_key = _hmac_sha256(region_key, service)
    return _hmac_sha256(service_key, "request")


class AssetClient:
    def __init__(
        self,
        access_key_id,
        secret_access_key,
        base_url=DEFAULT_ASSET_BASE_URL,
        region=DEFAULT_ASSET_REGION,
        service=DEFAULT_ASSET_SERVICE,
        timeout=DEFAULT_ASSET_TIMEOUT,
        poll_interval=DEFAULT_ASSET_POLL_INTERVAL,
        wait_timeout=DEFAULT_ASSET_WAIT_TIMEOUT,
        transport=None,
    ):
        self.access_key_id = _clean_required_string(access_key_id, "access_key_id")
        self.secret_access_key = _clean_required_string(secret_access_key, "secret_access_key")
        self.base_url = _normalize_base_url(base_url)
        self.region = _clean_required_string(region, "region")
        self.service = _clean_required_string(service, "service")
        self.poll_interval = float(poll_interval)
        self.wait_timeout = float(wait_timeout)
        if self.poll_interval < 0:
            raise ValueError("poll_interval must be greater than or equal to 0.")
        if self.wait_timeout <= 0:
            raise ValueError("wait_timeout must be greater than 0.")
        self._client = httpx.Client(timeout=timeout, transport=transport)

    def close(self):
        self._client.close()

    def _signed_headers(self, method, path, query_string, body_bytes, content_type):
        parsed = urlparse(self.base_url)
        host = parsed.netloc
        request_date = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        auth_date = request_date[:8]
        payload_hash = _hash_sha256(body_bytes)
        signed_headers = ["host", "x-content-sha256", "x-date", "content-type"]
        canonical_headers = "\n".join(
            [
                f"host:{host}",
                f"x-content-sha256:{payload_hash}",
                f"x-date:{request_date}",
                f"content-type:{content_type}",
            ]
        )
        canonical_request = "\n".join(
            [
                method,
                path,
                query_string,
                canonical_headers + "\n",
                ";".join(signed_headers),
                payload_hash,
            ]
        )
        credential_scope = f"{auth_date}/{self.region}/{self.service}/request"
        string_to_sign = "\n".join(
            [
                "HMAC-SHA256",
                request_date,
                credential_scope,
                _hash_sha256(canonical_request.encode("utf-8")),
            ]
        )
        signature = hmac.new(
            _signed_key(self.secret_access_key, auth_date, self.region, self.service),
            string_to_sign.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        authorization = (
            f"HMAC-SHA256 Credential={self.access_key_id}/{credential_scope}, "
            f"SignedHeaders={';'.join(signed_headers)}, Signature={signature}"
        )
        return {
            "Authorization": authorization,
            "Content-Type": content_type,
            "Host": host,
            "X-Content-Sha256": payload_hash,
            "X-Date": request_date,
        }

    def request(self, action, payload):
        action = _clean_required_string(action, "action")
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            raise ValueError("asset API payload must be a dictionary.")

        body_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        params = {"Action": action, "Version": DEFAULT_ASSET_VERSION}
        query_string = urlencode(params, quote_via=quote)
        path = "/"
        content_type = "application/json; charset=utf-8"
        headers = self._signed_headers("POST", path, query_string, body_bytes, content_type)
        url = f"{self.base_url}{path}?{query_string}"

        try:
            response = self._client.post(url, content=body_bytes, headers=headers)
        except httpx.HTTPError as exc:
            raise AssetAPIError(f"Asset API request failed for {action}: {exc}", action=action) from exc

        try:
            response_payload = response.json()
        except ValueError as exc:
            if response.status_code >= 400:
                raise AssetAPIError(
                    f"Asset API request failed for {action} with HTTP {response.status_code}: {response.text}",
                    status_code=response.status_code,
                    action=action,
                    response=response.text,
                ) from exc
            raise AssetAPIError(f"Asset API returned invalid JSON for {action}.", action=action) from exc

        if response.status_code >= 400:
            raise AssetAPIError(
                f"Asset API request failed for {action} with HTTP {response.status_code}: {response_payload}",
                status_code=response.status_code,
                action=action,
                response=response_payload,
            )

        metadata = response_payload.get("ResponseMetadata") if isinstance(response_payload, dict) else None
        if isinstance(metadata, dict) and metadata.get("Error"):
            error_payload = metadata["Error"]
            message = error_payload.get("Message") or json.dumps(error_payload, ensure_ascii=False)
            raise AssetAPIError(
                f"Asset API request failed for {action}: {message}",
                action=action,
                response=response_payload,
            )

        if isinstance(response_payload, dict) and isinstance(response_payload.get("Result"), dict):
            return response_payload["Result"]
        return response_payload

    def create_asset_group(self, name, description="", group_type=DEFAULT_ASSET_GROUP_TYPE, project_name="default"):
        payload = {
            "Name": _clean_required_string(name, "name"),
            "ProjectName": _clean_required_string(project_name or "default", "project_name"),
        }
        normalized_group_type = str(group_type or DEFAULT_ASSET_GROUP_TYPE).strip()
        if normalized_group_type:
            payload["GroupType"] = normalized_group_type
        if str(description or "").strip():
            payload["Description"] = str(description).strip()
        return self.request("CreateAssetGroup", payload)

    def create_asset(self, group_id, source_url, asset_type="Image", project_name="default", name=""):
        payload = {
            "GroupId": _clean_required_string(group_id, "group_id"),
            "URL": _validate_http_url(source_url, "source_url"),
            "AssetType": _clean_required_string(asset_type, "asset_type"),
            "ProjectName": _clean_required_string(project_name or "default", "project_name"),
        }
        if str(name or "").strip():
            payload["Name"] = str(name).strip()
        return self.request("CreateAsset", payload)

    def create_visual_validate_session(self, callback_url, project_name="default"):
        return self.request(
            "CreateVisualValidateSession",
            {
                "CallbackURL": _validate_http_url(callback_url, "callback_url"),
                "ProjectName": _clean_required_string(project_name or "default", "project_name"),
            },
        )

    def get_visual_validate_result(self, byted_token, project_name="default"):
        return self.request(
            "GetVisualValidateResult",
            {
                "BytedToken": _clean_required_string(byted_token, "byted_token"),
                "ProjectName": _clean_required_string(project_name or "default", "project_name"),
            },
        )

    def get_asset(self, asset_id, project_name="default"):
        return self.request(
            "GetAsset",
            {
                "Id": _clean_required_string(asset_id, "asset_id"),
                "ProjectName": _clean_required_string(project_name or "default", "project_name"),
            },
        )

    def get_asset_group(self, group_id, project_name="default"):
        return self.request(
            "GetAssetGroup",
            {
                "Id": _clean_required_string(group_id, "group_id"),
                "ProjectName": _clean_required_string(project_name or "default", "project_name"),
            },
        )

    def wait_for_asset_active(self, asset_id, project_name="default", *, newly_created=False):
        deadline = time.monotonic() + self.wait_timeout

        while True:
            if newly_created:
                asset_info = _get_newly_created_asset(self, asset_id, project_name, deadline)
                newly_created = False
            else:
                asset_info = self.get_asset(asset_id, project_name=project_name)
            status = str(asset_info.get("Status", "")).strip()
            normalized_status = status.lower()

            if normalized_status == ACTIVE_ASSET_STATUS:
                return asset_info

            if normalized_status in FAILED_ASSET_STATUSES:
                raise RuntimeError(describe_asset_failure(asset_id, asset_info))

            if normalized_status and normalized_status not in PROCESSING_ASSET_STATUSES:
                raise RuntimeError(f"Unexpected asset status for {asset_id}: {status}.")

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Timed out after {self.wait_timeout:g} seconds waiting for asset {asset_id} to become Active."
                )

            time.sleep(min(self.poll_interval, remaining))


class LASAssetClient:
    def __init__(
        self,
        api_key,
        base_url=DEFAULT_LAS_BASE_URL,
        timeout=DEFAULT_ASSET_TIMEOUT,
        poll_interval=DEFAULT_ASSET_POLL_INTERVAL,
        wait_timeout=DEFAULT_ASSET_WAIT_TIMEOUT,
        transport=None,
    ):
        self.api_key = _clean_required_string(api_key, "las_api_key")
        self.base_url = str(base_url or DEFAULT_LAS_BASE_URL).strip().rstrip("/") or DEFAULT_LAS_BASE_URL
        self.poll_interval = float(poll_interval)
        self.wait_timeout = float(wait_timeout)
        if self.poll_interval < 0:
            raise ValueError("poll_interval must be greater than or equal to 0.")
        if self.wait_timeout <= 0:
            raise ValueError("wait_timeout must be greater than 0.")
        self._client = httpx.Client(timeout=timeout, transport=transport)

    def close(self):
        self._client.close()

    def request(self, action, payload):
        action = _clean_required_string(action, "action")
        if not isinstance(payload, dict):
            raise ValueError("asset API payload must be a dictionary.")

        try:
            response = self._client.post(
                f"{self.base_url}/open/{action}",
                json=payload,
                headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            )
        except httpx.HTTPError as exc:
            raise AssetAPIError(f"LAS asset API request failed for {action}: {exc}", action=action) from exc

        try:
            response_payload = response.json()
        except ValueError as exc:
            if response.status_code >= 400:
                raise AssetAPIError(
                    f"LAS asset API request failed for {action} with HTTP {response.status_code}: {response.text}",
                    status_code=response.status_code,
                    action=action,
                    response=response.text,
                ) from exc
            raise AssetAPIError(f"LAS asset API returned invalid JSON for {action}.", action=action) from exc

        if response.status_code >= 400:
            raise AssetAPIError(
                f"LAS asset API request failed for {action} with HTTP {response.status_code}: {response_payload}",
                status_code=response.status_code,
                action=action,
                response=response_payload,
            )

        metadata = response_payload.get("ResponseMetadata") if isinstance(response_payload, dict) else None
        if isinstance(metadata, dict) and metadata.get("Error"):
            error_payload = metadata["Error"]
            message = error_payload.get("Message") or json.dumps(error_payload, ensure_ascii=False)
            raise AssetAPIError(f"LAS asset API request failed for {action}: {message}", action=action, response=response_payload)
        return response_payload.get("Result", response_payload) if isinstance(response_payload, dict) else response_payload

    def create_asset_group(self, name, description="", group_type=DEFAULT_ASSET_GROUP_TYPE, project_name="default"):
        payload = {
            "Name": _clean_required_string(name, "name"),
            "ProjectName": _clean_required_string(project_name or "default", "project_name"),
            "GroupType": _clean_required_string(group_type or DEFAULT_ASSET_GROUP_TYPE, "group_type"),
        }
        if str(description or "").strip():
            payload["Description"] = str(description).strip()
        return self.request("CreateAssetGroup", payload)

    def create_asset(self, group_id, source_url, asset_type="Image", project_name="default", name=""):
        payload = {
            "GroupId": _clean_required_string(group_id, "group_id"),
            "URL": _validate_http_url(source_url, "source_url"),
            "AssetType": _clean_required_string(asset_type, "asset_type"),
            "ProjectName": _clean_required_string(project_name or "default", "project_name"),
        }
        if str(name or "").strip():
            payload["Name"] = str(name).strip()
        return self.request("CreateAsset", payload)

    def get_asset(self, asset_id, project_name="default"):
        return self.request(
            "GetAsset",
            {"Id": _clean_required_string(asset_id, "asset_id"), "ProjectName": _clean_required_string(project_name or "default", "project_name")},
        )

    def wait_for_asset_active(self, asset_id, project_name="default", *, newly_created=False):
        deadline = time.monotonic() + self.wait_timeout
        while True:
            if newly_created:
                asset_info = _get_newly_created_asset(self, asset_id, project_name, deadline)
                newly_created = False
            else:
                asset_info = self.get_asset(asset_id, project_name=project_name)
            status = str(asset_info.get("Status", "")).strip()
            normalized_status = status.lower()
            if normalized_status == ACTIVE_ASSET_STATUS:
                return asset_info
            if normalized_status in FAILED_ASSET_STATUSES:
                raise RuntimeError(describe_asset_failure(asset_id, asset_info))
            if normalized_status and normalized_status not in PROCESSING_ASSET_STATUSES:
                raise RuntimeError(f"Unexpected asset status for {asset_id}: {status}.")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Timed out after {self.wait_timeout:g} seconds waiting for asset {asset_id} to become Active.")
            time.sleep(min(self.poll_interval, remaining))


def asset_uri_from_id(asset_id):
    return f"asset://{_clean_required_string(asset_id, 'asset_id')}"


def describe_asset_failure(asset_id, asset_info):
    error_payload = asset_info.get("Error") if isinstance(asset_info, dict) else None
    if isinstance(error_payload, dict):
        code = str(error_payload.get("Code") or "").strip()
        message = str(error_payload.get("Message") or "").strip()
        if code == "FaceMismatch":
            return (
                f"Asset {asset_id} failed: FaceMismatch - face consistency verification failed. "
                "The uploaded image does not match the verified person in this Asset Group. "
                "Use an image of the same person for this group, or pass backgrounds/products as normal reference images instead."
            )
        if code or message:
            return f"Asset {asset_id} failed: {code or 'AssetError'} - {message or asset_info}"

    return f"Asset {asset_id} failed moderation or processing: {asset_info}"
