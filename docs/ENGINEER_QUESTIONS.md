# Questions for an engineer

Every calculation question Archie can't settle without an engineer's judgment or a published source. Each one says what
Archie does today, why it matters, and what answer is needed. The repo rule is that no calculation value changes
without a cited source, so each answer should come with its source (table, edition, page).

Gathered 9 Dec 2026 from `DECISIONS.md` and `TODO.md`. Ordered by how much the answer could move a load.

## Could move a house's peak by 10% or more

**1. Glass behind inside blinds: what share of the sun's heat is radiant?** *Answered 12 Dec 2026: the contractor ignores inside blinds and curtains, so they're no longer counted (DECISIONS.md). Only needed again if that changes.*
- *Today:* `config/stored_heat.json` → `window_solar_inside_shade` is 0.0 (no source). All the sun's heat through
  blinded glass reaches the air in its own hour. Unshaded glass is 1.0 radiant and released over the day by the
  solar time series.
- *Why it matters:* on one saved house, light venetian blinds on every window cut the day's heat through glass by 38%
  (178 → 110 kWh), yet raised the building's peak by 29% (18.43 → 23.84 kW) and moved it from 15:00 to 13:00.
  Blinds should not raise the peak.
- *Needed:* the radiant fraction for glass with interior shading (ASHRAE Fundamentals Ch 15 interior-shading tables,
  or Ch 18), and whether it depends on the blind type.

**2. Are Archie's own radiant and conduction time series close enough to ASHRAE's published tables?**
- *Today:* the Radiant Time Series method (ASHRAE Fundamentals 2009 Ch 18) with every time series worked out by
  Archie's own heat balance from AIRAH 2007 material properties, because the published tables (Ch 18 Tables 16, 19,
  20) weren't available. Checked against only one row of Table 19 and one journal paper.
- *Needed:* a copy of those tables (or an engineer's spot check of light, medium and heavy rooms with 10/50/90% glass)
  so every row can be compared. A difference over 2 points per hour would need explaining before anything changes.

**3. Constructions not shown on the drawings.**
- *Today:* the lightest typical construction (framed walls, metal roof, plasterboard partitions), a 100 mm slab on
  ground, and floor finish by room use. Light construction gives the least stored-heat credit, so the most cautious
  peak.
- *Needed:* is lightest-typical the right default for Sydney houses, or should it be brick veneer and tiles?

**4. Wall types printed in the drawing legend (Dincel 200, brick cavity, stud wall).**
- *Today:* Archie reads the labels and shows them "for review, not used in the calculation".
- *Needed:* (a) what evidence is enough to match a legend type to a particular wall; (b) a cited U-value for each type.

## Could move a load by a few percent

**5. Equipment heat: radiant split.**
- *Today:* 0.0, so all equipment heat reaches the air at once (ASHRAE Ch 18 Tables 6–12 weren't available).
- *Needed:* radiant fractions for typical house appliances and for hooded cooking appliances.

**6. Lighting radiant fraction.**
- *Today:* 0.40, the lower end of ASHRAE's range for recessed fluorescent with a lens.
- *Needed:* a value for LED downlights.

**7. Safety factor: where, and how much?**
- *Today:* 1.0 (no allowance) in the draft calculation (`config/ai_preliminary_assumption_pack.json`). Checks make
  sure a factor is applied only once, but where it belongs hasn't been decided.
- *Needed:* does an engineer expect a safety or diversity factor in a residential cooling load, and on which total?

**8. Negative loads.**
- *Today:* the sign policy for negative conduction and negative air loads (cool outside air at some hours) isn't
  settled.
- *Needed:* should a negative contribution be allowed to cancel other gains in the same hour, or be taken as zero?

**9. Outside air and infiltration.**
- *Today:* checks stop the same air path being counted twice within a room. Whether outside air belongs to the room or
  to a central unit is open.
- *Needed:* the rule for a house with a ducted system: is outside air a room load or a unit load?

## Checks and labels (no load changes)

**10. The house self-check band of 39–108 W per cooled m².**
- *Today:* a load outside it shows a warning. It comes from only three checked houses (49, 83 and 90 W/m²) plus 20%.
- *Needed:* the range an engineer would query for a Sydney house.

**11. Design weather by suburb.**
- *Today:* one Sydney row (AIRAH Technical Handbook 2007, a 40-location extract of DA9) covers every Sydney suburb.
- *Needed:* the full AIRAH DA9 station data, or an engineer's view of whether western suburbs need their own values.

## How answers are used
Each answer goes into the config file named above, with its source, through a normal pull request. The Turramurra
reference job (14.48 kW) is recalculated, and any change over 1% is explained in that pull request.
