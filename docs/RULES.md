# Category order and automatic assignments

Use **Kategorien → Sortieren** to choose a level and move siblings with the
arrow buttons or by dragging. Alphabetical order uses German collation with
numeric sorting. A custom level keeps new entries at the end in alphabetical
order. Reset one level or all levels with the A–Z buttons. Only **Reihenfolge
speichern** commits the draft to this browser's local storage. No ledger
records change. The tree and category pickers share this order.

## Which assignment wins

All rules apply equally to booked, pending and scheduled items in all years.
The first of these that supplies a category wins:

1. Manual choice
2. Imported category, unless an account rule with `recheck` reassesses it
3. Merchant rule
4. Account rule
5. Conditional rule

No rule applies to confirmed statement summaries or PayPal wallet rows.
The sections below list only the further exclusions of each kind.

## Conditional rules

Select **+ Regel** next to a category without rules, **Regeln** next to one with
rules, or open **Bedingungsregeln** in the rule manager. Choose a target and combine up to ten conditions with all or any.
Name and purpose support normalized equality and substring matching. Account
conditions use the opaque account key. Amount comparisons use unsigned euro
amounts, with no thousands separators. Zero matches neither direction.
Transfers cannot be targets. Up to 100 conditional rules can be saved.

**Vorschau** posts the proposed and previous rule to /api/v1/filters with
preview enabled. The server evaluates the old and new match sets over all
stored years on active accounts. The count covers changed categories, including
removals. At most the first 100 changed bookings are returned. The other
counts cover protected bookings and remaining conflicts in the match sets.
A rule with no changes can still affect future bookings.

Likely internal transfers, possible card closing credits and source conflicts
are excluded. If several matching rules agree on a category it is
applied once. Different targets leave the booking uncategorized. Use
**Widersprüche** to open the competing rules. Narrow a rule or assign
the booking manually. Deleting a rule also requires a preview and can
restore another rule's result.

Changing an input discards the preview. Only the final save or delete sends
the exact proposed change with the preview revision and preview disabled.
Reload and preview again if the server rejects a stale change. Closing the
dialog before confirmation cancels the draft. No bank collection is requested.

## Merchant rules

**Händlerregeln** lists eligible payment partners across all years, grouped
by the server's rule ID. Include partners without rules to
create a rule. The same account, normalized name, currency and direction
(negative or nonnegative) match across all years. Possible card
closing credits and names starting with PayPal, Klarna or SumUp are not
eligible. The preview lists potentially
affected rows from the full snapshot. Deletion can uncover an account or conditional rule, so the
preview identifies potential changes without predicting a replacement.
Manual decisions and original assignments remain intact.

After a background refresh, saving rechecks only the selected merchant
groups, their account identities and target categories. Changes to group
membership, evidence or protection flags require a new review. Changes to
read markers or unrelated bookings leave the preview usable.

**Regelvorschläge prüfen** offers optional batch review for
categories with historical expressions. Only the paths are used. Expressions
are never shown or executed. Historical assignments do not prove which rule
caused them. Merchant rules ignore the amount and purpose, so inspect the
bookings before approving a broader match.

- The review uses the full authenticated snapshot independently of visible
  date and list filters. It refuses an incomplete range. No extra reads are
  needed. The batch sends the year of each representative booking.
- Require three distinct booked items with the same manual or original category.
  Suggestions and automatic assignments supply no evidence. Conflicting
  assignments or sources, existing rules, automatic assignments, rule
  conflicts, protected uncategorized bookings, possible transfers, changed
  account names, ambiguous identities and invalid categories block a proposal.
- Nothing is preselected. Search retains selections. Preview the entire batch
  before saving. Only the final confirmation posts to /api/v1/category.
  The [v1 API](API.md) limits batches to 5,000 changes and 2 MiB.
- The server checks representative bookings and current rules. Other evidence
  can change before saving. After a conflict or uncertain write outcome, reload
  and review again. Remove individual rules in **Händlerregeln**.

## Ordered account rules

The setup agent can maintain a private `preferences.json` in the viewer state
directory. Its optional `rules` array is independent of imported expressions.
The viewer never executes source expressions. For example, this invented
rule matches either a positive booking with a given purpose or a name pattern.

```json
{
  "rules": [{
    "category": ["Example", "Refund"],
    "any": [
      [["purpose", "sample refund"], ["amount", ">0"]],
      [["name", "Fictional*Workshop"]]
    ]
  }]
}
```

Alternatives use OR. Each nonempty alternative is an AND of field and value
pairs. Use `local_account` for the export account number and `remote_account`
for the counterparty number. Both ignore spaces and compare the entire number.
Use `name`, `purpose`, `booking_text` or `text` (all three together) for
case-insensitive substring searches with normalized whitespace. An asterisk
matches any sequence. Signed `amount` supports >0, <0, >=0 and <=0.

The first matching account rule wins. Explicit transfer targets are allowed.
Source conflicts are excluded. Set `recheck` to true only with owner
instructions to reassess every item whose imported category equals the `category` of that rule. All account
rules then apply to these rows in order. They keep the original value separately and
may become uncategorized. The publisher reads the same rules from the
`preferences.json` next to `choices` and writes their result as `category`. The category underneath stays in `rule_category`
and returns before the next import and in the viewer. Run the publisher after
changing a rule. The projection never rewrites the source. Inspect priorities,
alternatives and assignment counts in **Regeln → Kontoregeln**.
**Regeln** next to a category lists the alternatives, assignment count and rank
of its account rules.
