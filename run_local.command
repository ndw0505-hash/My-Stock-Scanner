#!/bin/bash
cd "$(dirname "$0")"
echo "=============================================="
echo "  동원님 매매 판독기 - Mac 로컬 원클릭 업데이트"
echo "=============================================="
python3 -m pip install -q -r requirements.txt
python3 update.py
open index.html
