---
name: bank-sinatra-trade-republic
description: Set up the optional Trade Republic module, organize the web portal board and verify cash booking details in Bank Sinatra.
---

# Trade Republic setup

Use this module when the owner selects Trade Republic. Follow the
[provider guide](../../docs/PROVIDERS.md#trade-republic) for account
bindings, credentials, holdings and statements. Keep access decisions and
account-specific settings private to the installation.

## Portal board

1. Check the browser used by the installed collector first. Look for an
   existing signed-in Trade Republic tab and verify the intended account.
   Reuse it without signing out, closing it or moving it to another board
   permanently. A login screen in another browser says nothing about this
   session. If a challenge is needed, use the owner-started interactive
   flow and leave approval to the owner.
2. Offer a dedicated board during setup. With permission to customize
   the portal, reuse the **Bank Sinatra** board or create one with **Add
   page → Blank**. On a fresh empty board choose **Your Portfolio** under
   **Start custom board**. Double-click the board tab or press F2, enter
   **Bank Sinatra** and press Enter. Preserve existing boards and layouts.
3. Use **Add widget** to add **Your Performance**, **Your Orders** and
   **Savings plans** where missing. Verify all four panels are visible.
   Avoid duplicate widgets on subsequent runs. Leave trading controls alone.
4. **Cash → Transactions** opens the full history. **Wealth** opens the
   holdings view. Statements are in the profile menu. These controls are
   separate from the board widgets. Restore the original view after inspection.

## Verify cash descriptions and categories

The cash feed can omit both name and purpose. The next portal read fills them
from the portal's transaction list, an owner-started one also from the cash
statement, see the provider guide. Use the steps
below only for bookings that remain without a description afterwards.
Check for missing descriptions separately from missing categories.

- Open the matching transaction and inspect its detail panel. A reinvestment
  may contain a separate positive dividend under **Transaction**. Match the
  credit against that detail and keep the purchase separate.
- Verify the account, full booking date, currency, signed exact amount,
  event type and instrument. Resolve relative dates in the portal's time
  zone. Leave ambiguous matches open. Do not infer income from the sign.
- Preserve the original feed and booking ID. Use the installation's locked
  writer for verified enrichment and record the portal as supporting evidence.
  For a confirmed dividend use the instrument name and a purpose such as
  `Dividende · Example Fund`. Keep manual decisions intact.
- Check earlier assignments and follow the [account rule guide](../../docs/RULES.md#ordered-account-rules).
  Scope a dividend rule to the cash account, positive amount and verified
  dividend purpose. Use the owner's category. Check all years for unintended
  matches and confirm the resulting description, category, source and manual
  assignments in the viewer. Report gaps that still need portal evidence.
