# Controls

A control run drives a dataset's calendar with the authors' reference pipeline and scripted owner reports. **Positive** is the number of checkpoints at which the reference pipeline passed. **Tamper** is the number of single-defect variants of passing submissions. Each variant breaks one contracted property, and every one was rejected. These controls show that every checkpoint can be passed and that the checks catch defects. They are not a blind test of issue discovery, because the reference pipelines were written with knowledge of the cleaning rules.

| Dataset | Positive | Tamper |
| --- | --- | --: |
| Baseball | 119 of 119 | 30 |
| Brazilian E-Commerce | 26 of 26 | — |
| California Traffic Collision | 20 of 20 | 30 |
| Complex Oracle | 49 of 49 | 57 |
| Congress Legislators | 54 of 54 | 47 |
| Delivery Center | 33 of 33 (first 33 checkpoints) | 53 |
| EU Soccer | 11 of 11 (first 11 checkpoints) | 35 |
| F1DB | 77 of 77 | 36 |
| IMDb | 29 of 29 | 53 |
| OWID Indicators | 20 of 20 | 53 |
