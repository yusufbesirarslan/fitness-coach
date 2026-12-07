"""AWS adapters for the first-party analytics fence and reporting (INACTIVE).

Kept OUTSIDE ``app.services.product_analytics`` on purpose: that package stays
free of network and AWS imports (AST gates). These adapters are bound only by
``launch.apply`` when its code switch is on (OFF in this source).
"""
