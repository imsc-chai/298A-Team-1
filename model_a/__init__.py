"""Model A: retrieval-augmented hierarchical planner (Part 3).

  index.py     on-device retrieval index (hybrid keyword + embedding search, photo transcripts)
  planner.py   breaks a request into steps                      (next)
  executor.py  runs each step with retrieved items + tools     (next)
  agent.py     plugs Model A into the evaluation engine         (next)
"""
