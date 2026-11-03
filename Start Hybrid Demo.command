#!/bin/zsh
set -e
cd -- "${0:A:h}/app"
if [[ -x ../.venv/bin/python ]]; then
  HYBRID_PYTHON=../.venv/bin/python
elif [[ -x .venv/bin/python ]]; then
  HYBRID_PYTHON=.venv/bin/python
elif [[ -x '/Users/luketedford/Documents/Capstone Code/.venv/bin/python' ]]; then
  HYBRID_PYTHON='/Users/luketedford/Documents/Capstone Code/.venv/bin/python'
else
  print 'Create .venv in this project and install app/requirements-hybrid.txt. See docs/hybrid/README.md.'
  read 'REPLY?Press Enter to close.'
  exit 1
fi
export PYTHONDONTWRITEBYTECODE=1
export TOKENIZERS_PARALLELISM=false
export OMP_NUM_THREADS=4
export MKL_NUM_THREADS=4
if [[ ! -f instance/hybrid-demo/runtime.json ]]; then
  "$HYBRID_PYTHON" -B scripts/prepare_hybrid.py --output instance/hybrid-demo
fi
print 'Open http://127.0.0.1:8082/demo in your browser.'
exec "$HYBRID_PYTHON" -B start_demo.py --runtime-dir instance/hybrid-demo --storage-dir instance/hybrid-workflow --port 8082
