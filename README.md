# TECH LAP Warranty

An Odoo 19 application for managing product warranties, delivery-based warranty
creation, claims, returns, and warranty certificates.

## Features

- Configure warranty eligibility, duration, and terms on products.
- Create warranty records when eligible customer deliveries are validated.
- Create one warranty per delivered serial number, or one per non-serial
  delivery line with the delivered quantity.
- Support partial deliveries and backorders without duplicating warranties.
- Save product warranty terms and duration on each warranty record so later
  product changes do not rewrite existing warranties.
- Calculate inclusive warranty end dates and expire active warranties daily.
- Link customer invoices posted before or after delivery.
- Record claims, repair activity, returns, and replacement deliveries.
- Print an A4 warranty certificate with the warranty and customer details.
- Enforce warranty roles and prevent deletion of warranty and claim records.

## Requirements

- Odoo 19.0
- The `product`, `stock`, `sale`, `account`, and `repair` applications

## Installation

1. Copy the `techlap_warranty` directory into an Odoo addons path.
2. Restart Odoo if required by your deployment.
3. In Odoo, update the Apps list.
4. Search for **TECH LAP Warranty** and install it.

## Using the module

### Configure products

Open a product and use the **Warranty** tab. Enable **Has Warranty**, enter a
duration greater than zero, and add any warranty terms. Only warranty managers
can change these settings.

### Create warranties

Confirm a sales order, then validate its customer delivery. Warranties are
created from completed eligible delivery lines. Vendor receipts, internal
transfers, returns, and replacement deliveries do not create a new warranty.
Point of Sale transactions and past deliveries are not covered by automatic
creation.

Open **Warranties** to search and review warranty records. The list highlights
the status and supports filtering and grouping. Open a record to review coverage,
saved terms, related documents, return history, and claims in separate tabs.

### Claims and returns

Use **Warranties → Claims** to register and review claims. The form separates
the reported problem, inspection, and decision details. Normal approval is
limited to dates within the warranty coverage and active warranties. Claim
decisions require a reason. Repairs can be linked through the Repairs
application; the module does not automatically create stock moves or refunds.

Validated customer returns are recorded against the matching warranty when
their source delivery or explicit warranty link identifies it reliably.
Replacement deliveries remain linked to the approved claim and do not grant a
new full-length warranty.

### Roles

- **Warranty Sales**: view warranties and open claims.
- **Warranty Technician**: inspect and manage normal claim workflows.
- **Warranty Manager**: manage product warranty settings, warranties, and
  manager-only exceptions.
- **Stock users**: validate stock transfers; eligible completed deliveries
  create warranties automatically.

The module also supports authorized accounting users linking matching posted
customer invoices. Users cannot delete warranty or claim records.

## Automated tests

Run the module tests against a disposable Odoo database. For example:

```bash
docker compose run --rm odoo odoo \
  -d techlap_warranty_test \
  -i techlap_warranty \
  --test-enable \
  --test-tags /techlap_warranty \
  --max-cron-threads=0 \
  --stop-after-init \
  --no-http
```

The test database must be new and disposable. The automated tests cover warranty
dates and duration, delivery creation, serial numbers, backorders, invoices,
expiry, claims, returns, replacements, and role permissions. The certificate
test checks rendered HTML and report configuration. Real PDF conversion and
page count should also be checked by printing a certificate in a running Odoo
instance.

## Compatibility and language

This addon targets Odoo 19 and uses Odoo's standard ORM, views, access control,
scheduled actions, and QWeb reports. The current addon labels are primarily in
English, with a French translation included. To use it, install French in
Odoo's language settings and select French in the user's preferences. English
is used when the user's language is English. If French was installed before
adding this translation, update the module to load the new translation file.

## License

LGPL-3. See the Odoo manifest for the declared license.
