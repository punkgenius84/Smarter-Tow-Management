# Sample import files (made-up data)

Two small files to try **Customers → Import** and **Import past calls** with, in Codespaces or
on your own computer. Every name, phone number (555-01xx) and email address (example.com) is
made up.

- `customers-sample.csv`: 12 rows in a TowBook-style layout. Ten become new customers. One
  repeats an earlier phone number, so it's matched to that customer instead of creating a
  second one, and one has a phone that isn't a phone, so it's shown as a problem and skipped.
- `past-calls-sample.csv`: 13 past calls (pick any source name, for example `TowBook`). Twelve
  import as history; T-1013 has an impossible date, so it's shown as a problem and skipped.
  Calls are matched to the customers above by phone or name, and a call without a matching
  customer makes a new one.

Importing either file a second time adds nothing. Past calls are history only: they never
show on the dispatch board, in invoices, payments, receivables or reports.
