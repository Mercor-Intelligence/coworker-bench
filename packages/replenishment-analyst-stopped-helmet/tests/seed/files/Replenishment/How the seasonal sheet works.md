# How the seasonal replenishment sheet works

Owner: Damian Robbins, Replenishment
Last updated: 29 September 2026

## What it is

`Seasonal replenishment FW26.xlsx` covers the fall and winter 2026 (FW26) seasonal lines: snow sports
helmets, goggles, socks, gloves, base layers, accessories and tuning. It has one row for every store and
every seasonal item.

## Columns on the Store orders tab

| Column | Meaning |
|---|---|
| Store # | Store number |
| Store | Store name |
| District | Mountain, Denver Metro, Front Range, Utah or Idaho |
| SKU | Item number (stock keeping unit) |
| Description | Item name |
| Orderable | Y means the distribution centre (DC) can send the item to that store. N means it does not go on the truck, whatever the quantity says. |
| Order qty | How many go on the next truck, in selling units. A 10-pack of hand warmers counts as 1. |

## The weekly pull

1. The DC pulls the sheet at 15:00 every Thursday.
2. The DC saves a copy of the sheet as it was at 15:00 in `Replenishment/DC pulls/` and picks the next
   Monday's store trucks from that copy.
3. If the DC has less on hand than the sheet asks for, the DC caps the quantity and logs it.
4. Changes made after 15:00 go into the following week's file.

## Change log

Add a row to the Change log tab for every change you make: date and time, your user name, the store
number (or "all"), the SKU, the field, the old value and the new value. The note is optional.
The log starts again on the first of each month. Damian keeps the earlier months.

## Range reviews

Planning reviews which items stay in the range twice a year. Items being dropped are set to N by an import
from the planning system, which shows in the log as user "range-review import". Dropped items stay on the
sheet at N until the end of the season.

## Contacts

- Questions about the sheet: Damian Robbins or Candy Burns, Replenishment
- Stock on hand at the DC: Brittney Salazar
- Range reviews: Jude West, Planning
