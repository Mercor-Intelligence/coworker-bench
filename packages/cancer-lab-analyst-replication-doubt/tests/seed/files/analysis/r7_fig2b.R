# Fig 2B day-21 tumor volume, cohort 3. C. Mahler
d <- read.csv("data/r7/cohort3_day21_export.csv")
d <- subset(d, day == 21)
agg <- aggregate(volume_mm3 ~ group, data = d, FUN = mean)
print(agg)
red <- 1 - agg$volume_mm3[agg$group == "R-7"] / agg$volume_mm3[agg$group == "vehicle"]
cat(sprintf("reduction: %.1f%%\n", 100 * red))
print(t.test(volume_mm3 ~ group, data = d))
