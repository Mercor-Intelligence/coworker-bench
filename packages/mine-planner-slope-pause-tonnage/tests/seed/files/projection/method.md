# Kellbrook quarterly ore-production projection: how it is built

1. Weekly ore rate per block = the mean of that block's last four weekly ore tonnes hauled
   (haulage reports).
2. Saleable yield per block = the product yield in the current grade report.
3. Block saleable rate = ore rate x yield. Mine ore rate and mine saleable rate = the sums over
   the six blocks.
4. Quarter projection = weekly rates x 13 weeks (Q3 = 1 Jul - 30 Sep): Q3 ore mined and Q3
   saleable product.
5. Headroom = Q3 saleable product minus the Hanseong Q3 nomination.
6. The update is saved as `projection/Q3-2026-ore-projection-<report date>.md`, with a per-block
   table (ore rate, yield, saleable rate), the mine totals, the Q3 figures and the headroom.
