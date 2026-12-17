---
title: Can you tell these RTDs apart?
description: Use paired temperature and resistance readings to compare Pt1000 and two Ni1000 curves. See how a second point helps and how a single match can mislead.
---

# Can you tell these RTDs apart?

You know the temperature is 0 °C. Your meter reads 1000 Ω. Could this be a
Pt1000? A Ni1000? Which Ni1000?

**Predict first.** Write down which of those possibilities you can rule out.
Then try this ten-minute, software-only experiment with Python 3.11+ and
[`rtd-sensor`](../playground/index.md#install-rtd-sensor). You can use the
released 0.8.0 package.

## Run the experiment

[Download compare_curves.py](compare_curves.py){ .md-button .md-button--primary }

Save the file as `compare_curves.py`. In a terminal in that folder, run

```console
python compare_curves.py
```

The file uses the [public catalog](../documentation/using/catalog.md).
The comparison function lives in this exercise only. No hardware or additional
Python dependencies are needed.

## Start where the curves meet

At 0 °C all three models predict exactly 1000 Ω. Even a perfect reading
there leaves three possibilities. Repeating the reading at the same
temperature still gives you no information about their different slopes.

The script subtracts the model's predicted resistance from the observed
resistance. A positive **residual** means the reading is higher than the
prediction. A candidate stays within the exercise limit if every absolute
residual is at most 0.10 Ω. This is a limit you can change, chosen to make
the differences visible. It carries no claim about sensor accuracy.

## Move just a little

Try the second pair, **0.1 °C and 1000.44 Ω**. The numbers below are rounded
for display. The script checks the limit before rounding.

| Model ID | Predicted Ω | Residual Ω | Within ±0.10 Ω? |
|---|---:|---:|---|
| `ni1000_tk5000` | 1000.44275 | −0.00275 | Yes |
| `pt1000` | 1000.39082 | +0.04918 | Yes |
| `ni1000` | 1000.54857 | −0.10857 | No |

The closest prediction is TK5000. The result is still **ambiguous**.
Change `limit_ohms=0.10` near the bottom of the file to `0.11`, then to
`0.01`. The same reading leaves three possibilities and then one.
Changing your rule added no information about the probe.

## Add a point where the predictions separate

Restore the 0.10 Ω limit. The last example adds **50 °C and 1234.98 Ω**
to the original 0 °C observation. This second pair comes from the
[E+E Elektronik TK5000 table](https://www.epluse.com/fileadmin/data/product/r-t_characteristics/R_T_Characteristics_Ni1000_TK5000.pdf).
At 50 °C the three predictions differ by tens of ohms. Only TK5000 stays
within the limit at both temperatures.

Try replacing 1234.98 Ω with 1194.0 Ω, then 1291.1 Ω. Those values come
from the [Italcoppie Pt1000 chart](https://www.italcoppie.com/wp-content/uploads/2022/08/Pt1000-Resistance-Chart-A4.pdf)
and the [TE Ni1000SOT table](https://www.farnell.com/datasheets/2301873.pdf).
Finally try 1210 Ω. Even the closest model now misses the limit.

## Can one match be misleading?

Open Python in the folder where you saved the file. Generate a reading from
a **platinum** model whose resistance at 0 °C is 1000.05 Ω.

```python
from compare_curves import compare, show
from rtd_sensor.models import IEC60751RTDModel

platinum = IEC60751RTDModel(r0_ohms=1000.05)
reading = platinum.celsius_to_resistance(0.1)
models = ["pt1000", "ni1000", "ni1000_tk5000"]
trial = compare([(0.1, reading)], models, limit_ohms=0.01)
show(trial)
assert trial.within_limit == ("ni1000_tk5000",)
```

Only a **nickel** model passed. We know the reading came from platinum
because we generated it. The three candidates all assume exactly 1000 Ω
at 0 °C. None represents the actual reference resistance in this example.

Add the platinum model's 0 °C value and try again.

```python
trial = compare([(0.1, reading), (0.0, 1000.05)], models, limit_ohms=0.01)
assert trial.outcome == "none within limit"
```

A result always depends on the candidate list, the assumptions about each
model, the temperatures and the limit. If a temperature falls outside a
candidate's [valid range](../documentation/using/ranges-errors.md), the script
reports **incomplete** and leaves that candidate unscored.

For real measurements, obtain reference temperatures independently of the
model under test. Check the sensor documentation and consider
[measurement uncertainty](../api/uncertainty.md). A close reading alone
cannot establish probe identity or authorize changing the configured model.

[Return to the Playground](../playground/index.md)
