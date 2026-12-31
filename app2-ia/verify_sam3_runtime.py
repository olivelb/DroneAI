"""Exercise the SAM3 worker offline with a tiny, randomly initialized checkpoint.

No licensed weights or remote code are used. This tests the loading contract
and the inference pipeline, not the quality of predicted masks.
"""

import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory


def create_snapshot(directory: Path) -> str:
    import torch
    from transformers import CLIPTokenizer, Sam3Config, Sam3ImageProcessor, Sam3Model, Sam3Processor

    torch.manual_seed(7)
    # Preserve the deployed 1008 px input, using a 12 x 12 patch grid to keep
    # the image build small and CPU-only. One layer suffices for the API check.
    layers = {"hidden_size": 32, "intermediate_size": 64, "num_attention_heads": 4}
    encoder = dict(layers, num_layers=1)
    config = Sam3Config(
        vision_config={
            "backbone_config": dict(
                layers,
                model_type="sam3_vit_model",
                num_hidden_layers=1,
                image_size=1008,
                patch_size=84,
                pretrain_image_size=168,
                window_size=6,
                global_attn_indexes=[0],
            ),
            "backbone_feature_sizes": [[48, 48], [24, 24], [12, 12]],
            "fpn_hidden_size": 32,
        },
        text_config=dict(
            layers,
            model_type="clip_text_model",
            vocab_size=8,
            num_hidden_layers=1,
            projection_dim=32,
            max_position_embeddings=32,
            bos_token_id=0,
            eos_token_id=1,
            pad_token_id=1,
        ),
        geometry_encoder_config=encoder.copy(),
        detr_encoder_config=encoder.copy(),
        detr_decoder_config=dict(encoder, num_queries=4),
        mask_decoder_config={"hidden_size": 32, "num_attention_heads": 4},
    )
    model = Sam3Model(config)
    vocab = {"<|startoftext|>": 0, "<|endoftext|>": 1, "c": 2, "a": 3, "r</w>": 4}
    processor = Sam3Processor(Sam3ImageProcessor(), CLIPTokenizer(vocab=vocab, merges=[]))
    model.save_pretrained(directory)
    processor.save_pretrained(directory)
    return hashlib.sha256((directory / "model.safetensors").read_bytes()).hexdigest()


def verify(directory: Path) -> None:
    from PIL import Image
    from sam3_backend import Sam3Backend

    digest = create_snapshot(directory)
    options = dict(model_directory=str(directory), model_id="droneai/synthetic-sam3", model_revision="1" * 40)
    try:
        Sam3Backend(**options, model_sha256="0" * 64).load_model()
    except RuntimeError as error:
        if "does not match SAM3_MODEL_SHA256" not in str(error):
            raise
    else:
        raise RuntimeError("SAM3 accepted a mismatched checkpoint digest")

    backend = Sam3Backend(**options, model_sha256=digest)
    tile = directory / "sample.png"
    Image.new("RGB", (80, 64), "white").save(tile)
    detections, attempt = backend.run(str(tile), "car", 0.0)
    if not detections or any(item["class_name"] != "car" for item in detections):
        raise RuntimeError("SAM3 did not return the expected prompted results")
    manifest = attempt["model_manifest"]
    if manifest["identity"]["artifact_sha256"] != digest or manifest["backend"] != "sam3":
        raise RuntimeError("SAM3 inference did not record the verified artifact")
    print("SAM3 offline roundtrip passed", manifest["libraries"], manifest["runtime"], len(detections))


if __name__ == "__main__":
    with TemporaryDirectory(prefix="sam3-smoke-") as work:
        os.environ.update(
            HF_HOME=work,
            HF_HUB_OFFLINE="1",
            TRANSFORMERS_OFFLINE="1",
            HF_HUB_DISABLE_TELEMETRY="1",
            TOKENIZERS_PARALLELISM="false",
        )
        verify(Path(work))
