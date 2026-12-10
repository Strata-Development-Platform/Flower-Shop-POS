# Reference scripts (proven, read-only provenance)

These are the scripts that produced the King William captures this importer
consumes. They are kept for provenance and for building a bundle by hand; the
reusable, customer-agnostic path is `operational/acquire.py`. Paths and tenant
URLs inside them are examples and are not imported by the package.

| Script | Role |
| --- | --- |
| capture_customers.py | GET the customer listing grid (mui render) |
| export_sales_report.py | Export the payment-basis Sales report as CSV |
| export_catalog.py / export_reports.py | Capture catalog and report grids |
| detail_crawler.py | Paced, resumable order detail pages |
| kw_import_archive.py / kw_import_items.py | Proven King William importer SQL/shape |
| kw_apply_sync.py / kw_recon_capture.py | Proven delta-apply and recon capture |
| parse_details.py | Proven raw detail -> normalized order shape |
