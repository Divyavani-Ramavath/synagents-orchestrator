"""Phase 6: the Reporting Agent's machinery.

  periods.py          which time span a report covers, in which time zone
  queries.py          the SQL behind every number in a report
  recommendations.py  plain-English advice, each with the data behind it
  builder.py          puts the query results together into one report
  export.py           the same report as CSV, or as a PDF with charts
  service.py          generate (without duplicates), list, schedule, recover

The rule for the whole package: a number in a report comes from a database
query, or it is not shown. Where a query finds nothing, the report says
"No data for this period" instead of showing a 0.
"""
