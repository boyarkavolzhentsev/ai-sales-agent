"""The website HTTP boundary (Stage 21): a small FastAPI application and nothing else.

Its only job is to authenticate, validate, store durably and answer. It contains no business
logic, starts no background work and never calls a provider: Stage 6 and everything after it run
in the existing scheduled ``service-tick``. Importing this package has no side effects.
"""
