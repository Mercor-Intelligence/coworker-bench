# R-7 reanalysis for the R01 renewal: working log

Target: Mahler et al. 2026, Fig 2B. Day-21 volume, cohort 3, vehicle (control) vs R-7: 61% reduction.

Data: `data/r7/cohort3_day21_export.csv` (caliper database export). Script: `analysis/r7_fig2b.R` (from Cliff's
repo).

| run | date | what | reduction at day 21 |
|---|---|---|---|
| 1 | Sep 29 | method as written in the paper, from the export | 26.5% |
| 2 | Oct 2 | Cliff's `r7_fig2b.R` unchanged, same export | 26.5% |
| 3 | Oct 6 | fresh export from the caliper database, Cliff's script | 26.5% |

Oct 7: compared the ELN export (`notebook/`) with Table S2. Vehicle (control) animals all match. R-7 animals that differ:

| mouse | ELN day 21 (mm3) | Table S2 (mm3) |
|---|---|---|
| 3-11 | 702 | 118 |
| 3-13 | 655 | 96 |
| 3-14 | 688 | 141 |
| 3-17 | 671 | 112 |
| 3-19 | 640 | 104 |

The other five R-7 animals match.
