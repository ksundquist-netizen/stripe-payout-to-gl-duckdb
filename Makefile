.PHONY: demo test install

PYTHON ?= python3

install:
	$(PYTHON) -m pip install -r requirements.txt

demo:
	$(PYTHON) run.py

test:
	$(PYTHON) -m pytest -v
