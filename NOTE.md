# What I built and why

## What it is, and who it is for

The tool is a matcher. It takes a buyer's requirement, entered as a form, free
text, a CLI command or JSON. It returns a ranked shortlist in which every result
shows the checks it passed, the warnings that apply and the points behind its
score. It also lists suppliers that fail just one requirement ("near misses"),
lets a user hold a supplier's capacity for 48 hours, and recommends who should
get which supplier when buyers compete.

**The user is Veridia's sourcing team**, working on a buyer's behalf, not the
buyer directly. The data needs a human in the loop:

- 31 suppliers share one suspicious certificate expiry date.
- 57 tiny firms claim very large capacity.
- 10 suppliers have no lead time on record.
- Holding capacity is a commitment to a supplier.

The tool's job is to make that person fast and right, and to tell them what to
check. A buyer-facing version would be the same API with fewer controls.

## How it decides

1. **Hard checks (pass/fail):**
   - Material.
   - Process. "Machined to order" means CNC milling or turning.
   - Each required certificate is still valid on the day the parts are ready.
   - Quantity is within the supplier's order range.
   - Lead time fits the deadline, after subtracting any shipping time.
2. **Score out of 100, with fixed published weights:**

   | Factor | Points |
   |---|---|
   | On-time delivery record | 35 |
   | Weeks to spare before the deadline | 25 |
   | How long the certificate stays valid after the parts are ready | 15 |
   | Capacity headroom | 10 |
   | Export experience | 10 |
   | Audit recency | 5 |

   Unknown values score a neutral 0.5 and are flagged. They are never guessed and never counted as zero.
3. **Explanation:** passed and failed checks, warnings, the points behind each
   factor, and a funnel showing how 990 suppliers became, say, 33.

## Defending one choice: fixed weights, no model in the ranking

A sceptical colleague will ask why I don't learn the weights or let an LLM rank.
Learning needs outcomes, such as which matches led to orders that arrived on
time, and the dataset has none. Learned weights would fit noise. An LLM ranking
is not reproducible, cannot be audited and breaks the brief's rule that the same
request gives the same answer.

Fixed weights will be wrong in places, but they are **visibly** wrong. Every
point is shown, the weights live in one dictionary, and tests check that each
breakdown adds up to its score. Once Veridia has outcome data, it can tune those
numbers. Until then, an explainable ranking that is a little off is worth more
than an opaque one that might be better.

## Timing and determinism

`as_of` is part of every request. It defaults to the day the request is asked
and is stored with each version. The ranking reads no clock, so replaying
version 1 of a request a month later gives the identical list, which a test
checks. Ties are broken by supplier ID.

A certificate counts only if it is still valid on the **ready date**
(`as_of` + lead time). A certificate valid today that lapses before the parts
ship is no use to a quality-conscious buyer. Because this buyer orders in
batches over time, a certificate that lapses within a year of the first batch
also triggers a warning.

Changing a requirement creates a new version, answered as of the day it is
asked, and releases the old version's holds.

**"Within six weeks" is ambiguous.** It could mean ready to ship or delivered to
Germany. The data has no transit times, so `transit_weeks` defaults to 0 and
every answer states that assumption. The choice matters a great deal for
Buyer A:

| Shipping weeks allowed | Matches for Buyer A |
|---|---|
| 0 | 33 |
| 2 | 23 |
| 3 | 10 |
| 4 | 0 |

Sea freight to Germany takes about 4–5 weeks. A tool that silently assumed
either meaning would mislead the buyer, so it asks instead.

## The data

I read all 1,000 rows. Principle: never guess, never drop anything silently,
and log every action in `reports/data_issues.csv`.

| Problem | Count | What the tool does |
|---|---|---|
| Same company listed twice: identical in every field except the ID and name suffix ("Pvt Ltd" / "Private Limited") | 10 | Merged; the extra listing is shown as an alias |
| One ID used by two different companies | 10 | Both kept; the second becomes e.g. `VM1624-2` |
| On-time delivery over 100% (up to 142.6%), with A/B/C ratings that contradict each other | 10 | Treated as unknown; the rating column is ignored |
| Lead time missing | 10 | Never ranked; listed under "needs confirmation" |
| Certificate expiry 2028-06-30 shared by 31 suppliers (the next most common date is shared by 7), mostly ideal aluminium CNC shops | 31 | Flagged "looks bulk-entered, verify" |
| Micro firms (18–35 staff) claiming 26,000–40,000 units a month | 57 | Flagged "verify capacity" |
| One expiry date covering several certificates | all rows | Assumed to apply to all of them (stated) |
| `status` column | all rows | Always "active", so it carries no information |

I flagged the 2028-06-30 cluster rather than demoting it. Hiding suppliers
because their data looks too tidy is a judgement the sourcing team should make
with the warning in front of them.

## Two buyers at once

| | Buyer A | Buyer B |
|---|---|---|
| Order | 1,000 aluminium CNC parts | 1,500 stainless sheet-metal parts |
| Suppliers that qualify | 33 | 1 (**VM1006**) |

VM1006 qualifies for both buyers, but it can make only 1,500 units a month and
together they want 2,500. Buyer B's order alone uses all of VM1006's monthly
capacity, and its 6-week lead time leaves no slack, so the tool warns about
both.

What happens next:

- **Recommendation.** Buyers with the fewest options are served first. B gets
  VM1006 and A gets its top supplier, VM1229. A loses nothing, because VM1006 is
  only A's 21st choice. The outcome does not depend on arrival order, which a
  test checks.
- **Live use.** On A's screen, VM1006 carries the warning "only matching
  supplier for another open request". Holds are written under a database write
  lock. If B holds VM1006 first, A's attempt gets a 409 that says why. In a test
  where 20 threads race for the same capacity, exactly one wins.
- **Scarcity is shown, never added to the score.** The ranking stays
  reproducible.
- **If B loses VM1006 anyway,** the near-misses list is B's fallback. VM1544
  qualifies at 2,000 units or more. VM1081 and VM1425 qualify if B can wait 12
  or 10 weeks.

## Where AI is used

AI is used in one place: turning free text into a draft form. The model's output
is filtered to known fields, validated like any other input and shown to the
user to confirm before any search runs. A rule-based parser does the same job
offline and in tests. Cleaning and ranking stay deterministic and testable.

## Left out, on purpose

- **Prices and quotes:** there is no data.
- **Logistics routing:** replaced by an explicit shipping-time field.
- **User accounts:** this is an internal prototype.
- **Learned ranking:** there are no outcomes to learn from.
- **A real capacity calendar:** monthly capacity minus holds stands in for it.
- **Multi-part RFQs.**
- **Demoting suspicious data:** flagged instead (see above).

## How I'd know it's working

- How often the sourcing team holds or contacts a top-5 supplier.
- How often a shortlist turns into a purchase order.
- **Data accuracy:** the share of claims (certificate, lead time, capacity) that
  suppliers confirm when contacted. This tells us how far to trust the scores.
- Ready dates actually met against the dates predicted.
- The zero-result rate, and which funnel step causes it. That shows where
  supply is thin, for example stainless sheet metal.
- Time from request to shortlist, compared with the manual process.

Today, 67 tests pin down the behaviour described above.
