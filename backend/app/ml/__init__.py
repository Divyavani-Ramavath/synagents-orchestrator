"""The machine-learning parts of the Predictive Failure Agent (Phase 3).

Split into small pieces so each one can be explained and tested on its own:

  features.py     turns stored snapshots into a table of numbers for the model
  model_store.py  saves and loads the trained model with joblib
  trainer.py      the training pipeline, including the honest evaluation
  forecast.py     straight-line trend fitting: "disk full in about 3 hours"
  risk.py         turns all the signals into a 0-100 risk score and a reason

Nothing in this package imports FastAPI or LangGraph, so it can be used from a
script, a test or the orchestrator.
"""
