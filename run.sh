#!/bin/bash
# Restart the NeuConn Streamlit UI with persistent logging.
set -u
cd "$(dirname "$0")"

if [ -x /home/clivewong/anaconda3/bin/python ]; then
  PYTHON_BIN=/home/clivewong/anaconda3/bin/python
else
  PYTHON_BIN="$(command -v python3 || command -v python)"
fi

PID_FILE=".neuconn/streamlit.pid"
if [ -f "$PID_FILE" ]; then
  OLD_PID="$(cat "$PID_FILE" 2>/dev/null || true)"
  if [ -n "${OLD_PID:-}" ] && kill -0 "$OLD_PID" 2>/dev/null; then
    kill "$OLD_PID" 2>/dev/null || true
    sleep 1
  fi
  rm -f "$PID_FILE"
fi

# A stale process may still own the port without a PID file.
if command -v fuser >/dev/null 2>&1 && fuser 8501/tcp >/dev/null 2>&1; then
  fuser -k 8501/tcp >/dev/null 2>&1 || true
  sleep 1
fi

mkdir -p .neuconn/logs

UPLOADER_PID_FILE=".neuconn/uploader.pid"
if [ -f "$UPLOADER_PID_FILE" ]; then
  OLD_UPLOADER_PID="$(cat "$UPLOADER_PID_FILE" 2>/dev/null || true)"
  if [ -n "${OLD_UPLOADER_PID:-}" ] && kill -0 "$OLD_UPLOADER_PID" 2>/dev/null; then
    kill "$OLD_UPLOADER_PID" 2>/dev/null || true
    sleep 1
  fi
  rm -f "$UPLOADER_PID_FILE"
fi
if command -v fuser >/dev/null 2>&1 && fuser 8502/tcp >/dev/null 2>&1; then
  fuser -k 8502/tcp >/dev/null 2>&1 || true
  sleep 1
fi
setsid nohup "$PYTHON_BIN" -m neuconn_app.uploader_server --port 8502 \
  >> .neuconn/logs/uploader.log 2>&1 &
echo $! > .neuconn/uploader.pid

cd neuconn_app
setsid nohup "$PYTHON_BIN" -m streamlit run app.py \
  --server.headless=true \
  --server.port=8501 \
  --server.fileWatcherType none \
  >> ../.neuconn/logs/streamlit.log 2>&1 &
echo $! > ../.neuconn/streamlit.pid
echo "NeuConn started (pid $(cat ../.neuconn/streamlit.pid))"
echo "Log: $(pwd)/../.neuconn/logs/streamlit.log"
