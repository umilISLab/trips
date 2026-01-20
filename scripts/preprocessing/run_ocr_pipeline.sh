#!/bin/bash

set -e

HOST="127.0.0.1"
PORT="8000"
CLIENT_SCRIPT="dotsocr_inference.py"
GPU_ID="0"
LOG_DIR="logs"
SERVER_LOG_FILE="${LOG_DIR}/vllm_server.log"

cleanup() {
    echo ""
    echo "[Orchestrator] Script finished. Cleaning up..."
    if [ ! -z "$SERVER_PID" ] && kill -0 "$SERVER_PID" 2>/dev/null; then
        echo "[Orchestrator] Shutting down vLLM server (PID: $SERVER_PID)..."
        kill -SIGTERM "$SERVER_PID"
        wait "$SERVER_PID" 2>/dev/null
        echo "[Orchestrator] Server shut down."
    else
        echo "[Orchestrator] Server process not found or already stopped."
    fi
}

trap cleanup EXIT INT TERM

echo "[Orchestrator] Setting up environment..."
git clone https://github.com/rednote-hilab/dots.ocr.git
export HF_MODEL_PATH="./dots.ocr/weights/DotsOCR"
export PYTHONPATH=$(dirname "$HF_MODEL_PATH"):$PYTHONPATH
export CUDA_VISIBLE_DEVICES="$GPU_ID"

sed -i '/^from vllm\.entrypoints\.cli\.main import main$/a\
from DotsOCR import modeling_dots_ocr_vllm' `which vllm`

mkdir -p "$LOG_DIR"
echo "[Orchestrator] Starting vLLM server in the background..."
vllm serve ${HF_MODEL_PATH} \
    --host "$HOST" \
    --port "$PORT" \
    --tensor-parallel-size 1 \
    --gpu-memory-utilization 0.25 \
    --served-model-name "model" \
    --chat-template-content-format "string" \
    --trust-remote-code \
    --task "generate" \
    --tokenizer-mode "auto" \
    --max-model-len 32768 \
    --enable-prefix-caching \
    --max-num-seqs 32 \
    --max-num-batched-tokens 16384 \
    --enable-chunked-prefill \
    --generation-config . \
    &> "${SERVER_LOG_FILE}" &

SERVER_PID=$!
echo "[Orchestrator] Server started with PID: $SERVER_PID"

# --- 3. Wait for the Server to be Ready ---
echo "[Orchestrator] Waiting for server to become healthy at http://${HOST}:${PORT}/health ..."
MAX_WAIT=300 # seconds
SECONDS_WAITED=0
while ! curl --silent --fail "http://${HOST}:${PORT}/health" > /dev/null; do
    if [ $SECONDS_WAITED -ge $MAX_WAIT ]; then
        echo "[Orchestrator] ERROR: Server did not become healthy within $MAX_WAIT seconds." >&2
        exit 1
    fi
    sleep 2
    SECONDS_WAITED=$((SECONDS_WAITED + 2))
done
echo "[Orchestrator] Server is healthy!"

echo ""
echo "[Orchestrator] Running the Python client script: ${CLIENT_SCRIPT}"
echo "------------------------------------------------------------"
python3 "${CLIENT_SCRIPT}"
echo "------------------------------------------------------------"
echo "[Orchestrator] Python client script finished."
