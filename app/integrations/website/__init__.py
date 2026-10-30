"""The website communication channel (Stage 21): a provider-neutral adapter, not a crawler.

Website -> signed HTTP request -> durable inbox -> (service-tick) Stage 6 -> Telegram review
-> Stage 8 -> website callback or polling. Nothing here decides anything about a sale.

Importing this package does nothing: no I/O, no provider call, no web framework. ``urls`` and
``signing`` are pure and also used by the local configuration checks.
"""
