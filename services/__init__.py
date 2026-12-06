"""Application services.

Logic that outlives a single request -- deployment orchestration, approval counting,
notification dispatch -- kept out of the routers so a router reads as request
handling and nothing else.
"""
