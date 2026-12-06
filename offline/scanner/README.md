# Scanner preview

The Scanner HTTP API and worker here are checkout-only. Run
`python -m tests.sc04_preview` for the authored browser fixture. The preview serves
its own generated Scanner assets from the source tree. Those assets and historical
pregame and research preview assets are excluded from the installed image and
wheel. Predict keeps its HTTP 410 routes and Data's retained odds replay endpoint.
