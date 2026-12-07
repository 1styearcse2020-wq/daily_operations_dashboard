# reports/repush/

The repush script (`scripts/atom_nokia_repush.py`, `REPORT_DIR`) writes its four CSVs
here on every run, with the run's time in the name (as before in
`/Data/techops_reco/Prayatna/`):

* `atom_orders_<YYYYmmdd_HHMMSS>.csv`
* `missing_orders_<...>.csv`
* `repush_success_orders_<...>.csv`
* `repush_full_audit_<...>.csv`

Nokia Jobs > Order Repush shows them per run, with downloads. CSVs in this folder are
ignored by git.
