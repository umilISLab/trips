import os
import torch
from vllm.sampling_params import GuidedDecodingParams

# Device Configuration
DEVICE = (
    "cuda"
    if torch.cuda.is_available()
    else "mps" if torch.backends.mps.is_available() else "cpu"
)
os.environ["CUDA_VISIBLE_DEVICES"] = "1"
TENSOR_PARALLEL_SIZE = 1

# Model Paths
MODEL_PATH = "RedHatAI/Qwen2.5-VL-72B-Instruct-FP8-Dynamic"
PROCESSOR_PATH = "Qwen/Qwen2.5-VL-72B-Instruct"
# MODEL_PATH = PROCESSOR_PATH = "Qwen/Qwen3-VL-30B-A3B-Instruct-FP8"

# File Paths
CONVOCATIONS_FILE = "./data/convocations.csv"
EARLY_OCR_DIR = "./output/ocr"
OUTPUT_DIR = "./output"

# PDF Processing
PDF_RENDER_SCALE = 4
PDF_DOWNLOAD_TIMEOUT = 120

# VLLM Configuration
VLLM_PARAMS = {
    "enforce_eager": False,
    "max_model_len": 16384,
    "gpu_memory_utilization": 0.90,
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
                        "enum": [
                            "header",
                            "title",
                            "main_content",
                            "note",
                            "footnote",
                            "table",
                        ],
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
# SAMPLE_DOCS_CONFIG = {
#     "num_samples": 20,
#     "filter_date_gte": 19191201,
#     "filter_date_lte": 19210407,
# }
SAMPLE_DOCS_CONFIG = None  # To process all documents in convocations file

VLM_TRANSCRIPTION_SYSTEM_PROMPT = (
    "You are an expert AI specializing in transcribing historical parliamentary records. "
    "Your task is to accurately extract structured information from document pages, "
    "including text, speaker, and content type, adhering strictly to the provided JSON schema. "
    "Pay close attention to layout cues and OCR text for reading order and content segmentation. "
)

VLM_TRANSCRIPTION_USER_PROMPT_TEMPLATE = """Transcribe accurately the following page taken from a historical Italian Parliamentary document. Use the OCR transcript as guidance for reading order, but mainly rely on the image for the content to transcribe since the transcription may be incomplete.

Split the sentences and extract:
    - speaker_name: the name of the speaker (e.g., "PRESIDENTE", "DEPRETIS", "FACTA, MINISTRO DELL'INTERNO", ...). If not present, infer it from previous sentences on the same page. The speaker remains consistent until a new speaker is explicitly mentioned in uppercase or a new section clearly begins. If not applicable (e.g. for headers, titles, notes, or footnotes), use "none"; if it cannot be inferred (e.g. when at the beginning of the page the text continues from the previous page) use "unknown".
    - sentence_type: the type of the sentence: `header`, `title`, `main_content`, `note`, `footnote`, `table`. `note` sentences may appear within the main content and are usually enclosed in parentheses, while `footnote` sentences are typically marked with a number in parentheses at the beginning and appear at the bottom of the page. Be sure to extract them as separate sentences, interrupting `main_content` objects.
    - sentence_content: the complete transcription of the sentence. Report exactly what is written in the document, including punctuation. If the sentence is broken across lines, reconstruct it as a single sentence. If the sentence is incomplete due to continuation on the next page, transcribe only what is visible on the current page. If the sentence includes special annotations (e.g., "*Si ride*"), include them in the transcription as a separate note. Always report text emphatization with italics.

Return the result in JSON using the following schema:
[
    {{
        "speaker": "<speaker_name>",
        "type": "<sentence_type>",
        "content": "<sentence_content>"
    }}
]

For example:

input:
Atti Parlamentari — 3945 - Camera dei Deputati
LEGISLATURA XX — 1ª SESSIONE — DISCUSSIONI — TORNATA DEL 28 GENNAIO 1898
della guerra per l'esercizio finanziario 1900-1901.
SANTINI . . . . . . . . . . . . . . . . . . . . 3954
GUGLIELMOTTI . . . . . . . . . . . . . . . . . . . . 3955
## Conversione in legge del Regio decretolegge 6 ottobre 1930, n. 1379 3956
IL PRESIDENTE mette ai voti tale proposizione.
(La Camera l'adotta all'unanimità).
Significa poi che domani *si farebbe risultare* delle acclamazioni nel processo verbale.
BROFFERIO, ministro dell'agricoltura. Si pre se nt aro no al la Ca me ra tre pe ti zio ni co i nu me ri 78 12, 78 13 e 78 16 .
E i paesi bimetallici si equilibrano coi paesi monometallici in oro. (*Si ride*) E i paesi monometallici d'argento superano i bimetallici d'oro e argento e i monometallici d'oro uniti insieme.
Voci. Segua! Continui!
FRASCHINI. Siccome è lecito a ciascun deputato di non accettare la proposta del presidente, io non vedo come sia possibile di non votare al-
(!) Il verbale tace di questa elezione. - Ci consta però dagli archivi della
Camera eh' essa fu effettivamente approvata in seduta.

output:
```json
[
    {{
        "speaker": "none",
        "type": "header",
        "content": "Atti Parlamentari — 3945 - Camera dei Deputati"
    }},
    {{
        "speaker": "none",
        "type": "header",
        "content": "LEGISLATURA XX — 1ª SESSIONE — DISCUSSIONI — TORNATA DEL 28 GENNAIO 1898"
    }},
        {{
        "speaker": "unknown",
        "type": "main_content",
        "content": "della guerra per l'esercizio finanziario 1900-1901."
    }},
    {{
        "speaker": "none",
        "type": "main_content",
        "content": "SANTINI 3954"
    }},
    {{
        "speaker": "none",
        "type": "main_content",
        "content": "GUGLIELMOTTI 3955"
    }},
    {{
        "speaker": "none",
        "type": "title",
        "content": "Conversione in legge del Regio decretolegge 6 ottobre 1930, n. 1379 3956"
    }},
    {{
        "speaker": "PRESIDENTE",
        "type": "main_content",
        "content": "mette ai voti tale proposizione."
    }},
    {{
        "speaker": "none",
        "type": "note",
        "content": "(*La Camera l'adotta all'unanimità*)."
    }},
    {{
        "speaker": "PRESIDENTE",
        "type": "main_content",
        "content": "Significa poi che domani *si farebbe risultare* delle acclamazioni nel processo verbale."
    }},
    {{
        "speaker": "BROFFERIO, MINISTRO DELL'AGRICOLTURA",
        "type": "main_content",
        "content": "Si presentarono alla Camera tre petizioni coi numeri 7812, 7813 e 7816."
    }},
    {{
        "speaker": "BROFFERIO, MINISTRO DELL'AGRICOLTURA",
        "type": "main_content",
        "content": "E i paesi bimetallici si equilibrano coi paesi monometallici in oro."
    }},
    {{
        "speaker": "none",
        "type": "note",
        "content": "(*Si ride*)."
    }},
    {{
        "speaker": "BROFFERIO, MINISTRO DELL'AGRICOLTURA",
        "type": "main_content",
        "content": "E i paesi monometallici d'argento superano i bimetallici d'oro e argento e i monometallici d'oro uniti insieme."
    }},
        {{
        "speaker": "VOCI",
        "type": "main_content",
        "content": "Segua! Continui!"
    }},
    {{
        "speaker": "FRASCHINI",
        "type": "main_content",
        "content": "Siccome è lecito a ciascun deputato di non accettare la proposta del presidente, io non vedo come sia possibile di non votare al-"
    }},
    {{
        "speaker": "none",
        "type": "footnote",
        "content": "(1) Il verbale tace di questa elezione. - Ci consta però dagli archivi della Camera ch'essa fu effettivamente approvata in seduta."
    }}
]
```

input:
{ocr_text}

output:
"""
