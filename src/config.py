import torch
from tesserocr import PSM
from vllm.sampling_params import GuidedDecodingParams

# Device Configuration
DEVICE = (
    "cuda:1"
    if torch.cuda.is_available()
    else "mps" if torch.backends.mps.is_available() else "cpu"
)
TENSOR_PARALLEL_SIZE = 1

# Model Paths
MODEL_PATH = "RedHatAI/Qwen2.5-VL-72B-Instruct-FP8-Dynamic"
PROCESSOR_PATH = "Qwen/Qwen2.5-VL-72B-Instruct"

# File Paths
CONVOCATIONS_FILE = "./data/convocations.csv"
OUTPUT_DIR = "./output"

# PDF Processing
PDF_RENDER_SCALE = 4
PDF_DOWNLOAD_TIMEOUT = 120
TESSERACT_LANG = "ita"
TESSERACT_PSM = PSM.AUTO_OSD
TESSERACT_PATH = "/usr/share/tesseract-ocr/5/tessdata/"

# VLLM Configuration
VLLM_PARAMS = {
    "enforce_eager": False,
    "max_model_len": 16384,
    "gpu_memory_utilization": 0.95,
    "limit_mm_per_prompt": {"video": 0, "image": 1},
    "max_num_batched_tokens": 2048,
    "max_num_seqs": 64,
    "enable_prefix_caching": True,
    "enable_chunked_prefill": True,
}
VLM_SAMPLING_PARAMS = {
    "temperature": 0.0,
    "frequency_penalty": 0.01,
    "max_tokens": 8192,
    "guided_decoding": GuidedDecodingParams(
        json={
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "speaker": {"type": "string"},
                    "type": {
                        "type": "string",
                        "enum": ["header", "title", "main_content", "note", "footnote"],
                    },
                    "content": {"type": "string"},
                },
                "required": ["speaker", "type", "content"],
            },
        }
    ),
}

# Knowledge Base
SPARQL_ENDPOINT = "https://dati.camera.it/sparql"

# Document Sampling for main pipeline (set to None to process all)
SAMPLE_DOCS_CONFIG = {
    "num_samples": 20,
    "filter_date_gte": 19191201,
    "filter_date_lte": 19210407,
}
# SAMPLE_DOCS_CONFIG = None # To process all documents in convocations file
