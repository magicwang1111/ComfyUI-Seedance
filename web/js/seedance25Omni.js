import { app } from "../../../scripts/app.js";

const OMNI_NODE = "ComfyUI-Seedance 2.5 Omni-to-Video";
const TEXT_NODE = "ComfyUI-Seedance Text-to-Video";
const FRAME_NODES = new Set([
    "ComfyUI-Seedance First-Frame-to-Video",
    "ComfyUI-Seedance First-Last-Frame-to-Video",
]);
const STANDARD_25 = "doubao-seedance-2-5-260628";
const STANDARD_26 = "doubao-seedance-2-6-261215";
const FLASH_MODEL = "doubao-seedance-2-5-flash-261115";
const SHORT_DURATIONS = Array.from({ length: 12 }, (_, i) => String(i + 4));
const FLASH_LIMITS = { image: 10, video: 5, audio: 5, asset: 20 };
const MEDIA_INPUTS = {
    image: { type: "IMAGE", limit: 30 },
    video: { type: "VIDEO", limit: 10 },
    audio: { type: "AUDIO", limit: 10 },
    asset: { type: "STRING", limit: 50 },
};

function dynamicInputName(mediaType, index) {
    return `${mediaType}_${String(index).padStart(2, "0")}`;
}

function setChoices(widget, choices, fallback) {
    if (!widget) {
        return;
    }
    widget.options.values = choices;
    if (!choices.includes(widget.value)) {
        widget.value = fallback;
    }
}

function updateGenerationOptions(node) {
    const widgets = Object.fromEntries((node.widgets ?? []).map((w) => [w.name, w]));
    const model = widgets.model?.value;
    const modern = [STANDARD_25, STANDARD_26, FLASH_MODEL].includes(model);
    const task = widgets.omni_reference_task_type?.value;
    const edit = task === "edit";
    const fixedRatio = edit || task === "extend" || (modern && FRAME_NODES.has(node.comfyClass));
    const defaults = node._seedanceChoices;
    if (widgets.draft) {
        widgets.draft.disabled = model !== STANDARD_25;
        if (widgets.draft.disabled) {
            widgets.draft.value = false;
        }
    }
    let resolutions = defaults.resolution;
    if (widgets.draft?.value) {
        resolutions = ["480p"];
    } else if (model === STANDARD_26) {
        resolutions = ["720p", "1080p", "4k"];
    } else if (model === FLASH_MODEL || model === "doubao-seedance-2-0-fast-260128" || model === "doubao-seedance-2-0-mini-260615") {
        resolutions = ["480p", "720p"];
    }
    setChoices(widgets.resolution, resolutions, widgets.draft?.value ? "480p" : "720p");
    setChoices(widgets.output_format, modern ? ["mp4", "mov"] : ["mp4"], "mp4");
    setChoices(widgets.ratio, fixedRatio ? ["adaptive"] : defaults.ratio, "adaptive");
    const durations = modern ? defaults.duration : SHORT_DURATIONS;
    setChoices(widgets.duration, edit ? ["-1"] : durations, modern ? "-1" : "5");
    if (node.comfyClass === OMNI_NODE) {
        stabilizeMediaInputs(node, model === FLASH_MODEL);
    }
    node.graph?.setDirtyCanvas(true, true);
}

function stabilizeMediaInputs(node, isFlash) {
    if (node._seedance25Stabilizing) {
        return;
    }

    node._seedance25Stabilizing = true;
    try {
        for (const [mediaType, config] of Object.entries(MEDIA_INPUTS)) {
            const limit = isFlash ? FLASH_LIMITS[mediaType] : config.limit;
            const pattern = new RegExp(`^${mediaType}_(\\d{2})$`);
            const matchingInputs = (node.inputs ?? [])
                .map((input, slot) => ({ input, slot }))
                .filter(({ input }) => pattern.test(input.name));

            const hasConnectedInput = matchingInputs.some(({ input }) => input.link != null);
            const emptyInputs = matchingInputs.filter(({ input }) => input.link == null);
            const emptyInputToKeep = hasConnectedInput ? emptyInputs[emptyInputs.length - 1] : emptyInputs[0];
            const emptyInputsToRemove = emptyInputs.filter((entry) => entry !== emptyInputToKeep);
            for (const { slot } of emptyInputsToRemove.reverse()) {
                node.removeInput(slot);
            }

            const connectedInputs = (node.inputs ?? [])
                .filter((input) => pattern.test(input.name) && input.link != null);
            connectedInputs.forEach((input, index) => {
                input.name = dynamicInputName(mediaType, index + 1);
                input.label = input.name;
                input.type = config.type;
            });

            const emptyInput = (node.inputs ?? [])
                .find((input) => pattern.test(input.name) && input.link == null);
            if (connectedInputs.length < limit) {
                if (emptyInput) {
                    emptyInput.name = dynamicInputName(mediaType, connectedInputs.length + 1);
                    emptyInput.label = emptyInput.name;
                    emptyInput.type = config.type;
                } else {
                    node.addInput(dynamicInputName(mediaType, connectedInputs.length + 1), config.type);
                }
            } else if (emptyInput) {
                node.removeInput(node.inputs.indexOf(emptyInput));
            }
        }
    } finally {
        node._seedance25Stabilizing = false;
    }
}

function scheduleStabilize(node) {
    if (node._seedance25StabilizeTimer != null) {
        window.clearTimeout(node._seedance25StabilizeTimer);
    }
    node._seedance25StabilizeTimer = window.setTimeout(() => {
        node._seedance25StabilizeTimer = null;
        updateGenerationOptions(node);
    }, 32);
}

app.registerExtension({
    name: "ComfyUISeedance.Seedance25OmniDynamicInputs",
    async beforeRegisterNodeDef(nodeType, nodeData) {
        if (nodeData.name !== OMNI_NODE && nodeData.name !== TEXT_NODE && !FRAME_NODES.has(nodeData.name)) {
            return;
        }

        const originalOnNodeCreated = nodeType.prototype.onNodeCreated;
        nodeType.prototype.onNodeCreated = function () {
            const result = originalOnNodeCreated?.apply(this, arguments);
            const node = this;
            node._seedanceChoices = {};
            for (const widget of node.widgets ?? []) {
                if (["resolution", "duration", "ratio"].includes(widget.name)) {
                    node._seedanceChoices[widget.name] = [...widget.options.values];
                }
                if (!["model", "omni_reference_task_type", "draft"].includes(widget.name)) {
                    continue;
                }
                const originalCallback = widget.callback;
                widget.callback = function () {
                    const result = originalCallback?.apply(this, arguments);
                    updateGenerationOptions(node);
                    return result;
                };
            }
            updateGenerationOptions(node);
            return result;
        };

        const originalOnConfigure = nodeType.prototype.onConfigure;
        nodeType.prototype.onConfigure = function () {
            const result = originalOnConfigure?.apply(this, arguments);
            scheduleStabilize(this);
            return result;
        };

        if (nodeData.name !== OMNI_NODE) {
            return;
        }
        const originalOnConnectionsChange = nodeType.prototype.onConnectionsChange;
        nodeType.prototype.onConnectionsChange = function () {
            const result = originalOnConnectionsChange?.apply(this, arguments);
            scheduleStabilize(this);
            return result;
        };
    },
});
