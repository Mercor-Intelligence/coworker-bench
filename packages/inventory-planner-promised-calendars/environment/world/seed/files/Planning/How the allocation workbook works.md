# How the allocation workbook works

Owner: Leigh Solis, inventory planning
Last updated: 14 September 2026

`Planning/Allocation workbook 2026.xlsx` holds this year's channel numbers for seasonal and core stock.

## Tabs

| Tab | What it holds |
|---|---|
| Holiday 2026 | One row per holiday product |
| Advent pre-book 2026 | Wholesale pre-book orders for this year's advent calendar |
| Advent pre-book 2025 | Last year's pre-book orders |
| Core restock | Core tea deliveries and their Web/Wholesale split |

## Holiday 2026 columns

- **Made**: units produced for the season.
- **Web**: units the website may sell.
- **Wholesale**: units for wholesale orders.
- **CS replacements**: units customer service keeps for replacing damaged or lost parcels.
- **Unallocated**: Made minus Web, Wholesale and CS replacements. It is a typed number, so update it when you change a split.
- **Notes**: free text.

## Website sync

The website reads the Web column of the Holiday 2026 tab at 17:30 every day and takes each product's Web number as its web allocation for the season. The site subtracts the web orders it has already taken, so a product whose web orders have reached its Web number shows as sold out, and a product with Web at 0 shows as coming soon. Each sync saves a copy of the workbook it read in `Planning/Website sync/`.

## Core restock

Each delivery is split between the web shelf and the wholesale shelf when it arrives. Fill in Web and Wholesale on the delivery's rows before the truck comes so the warehouse can put the stock away.
