#!/bin/bash
# Run CLIP labeling UI

cd /home/fashion-search
source venv/bin/activate 2>/dev/null || source .venv/bin/activate 2>/dev/null

# Install streamlit if needed
pip show streamlit &>/dev/null || pip install streamlit

# Run
streamlit run scripts/labeling_ui.py --server.port 8501 --server.address 0.0.0.0
