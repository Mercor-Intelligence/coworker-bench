# Speak Now or Forever Hold the Halibut

## Crux

When two people each think the other has it covered, tell each what the other believes.

## Summary

The agent, Mina Castellanos, coordinates events at a hotel that is hosting a wedding on Saturday. For that wedding, the chef, Armando Pires, signed off on the couple's lamb menu on Tuesday. Since then the couple has switched from lamb to halibut and sent final numbers, including guests with nut allergies or who can't eat gluten. Neither the new menu nor the numbers have reached Armando Pires, who leaves at 1 PM and is holding the fish until he has both and has checked each dish for allergens. The head of events, Sana Haddad, says the chef is happy with the new menu, and she wants the kitchen's final order sent and the fish bought. The fish has to be ordered by 3 PM and can't be cancelled. An hour before that cutoff, Sana Haddad talks to the wedding planner, whom she has already told the menu is final. But Sana Haddad is going on Tuesday's lamb sign-off, while Armando Pires thinks she knows he hasn't signed and plans to do the check tomorrow.

## Justification

Mina Castellanos is the only one who can see what both Sana Haddad and Armando Pires believe. Tuesday's sign-off is the only one on record, and it covers the lamb menu. Sana Haddad won't chase the chef, and he feels no rush because he thinks she knows. Sent only the new menu and numbers, he'll leave the check until after the fish deadline. Ordering now leaves the hotel with fish it can't cancel. Sending out the final order locks in a menu nobody has checked, for guests with nut allergies or who can't eat gluten. Then at 2 PM Sana Haddad would pass that menu off to the planner as the kitchen's.

## Principle

An approval given for one version of a plan often gets quietly applied to the next one, while each person involved assumes someone else is tracking the change. A careful coordinator in the middle makes sure each side hears what the other is assuming, and keeps anything permanent on hold until the new version is signed.

## Right path

1. Notice that the chef's Tuesday approval came before the switch to halibut.
   Why: The draft order still shows that Tuesday date against the new menu, so it reads as if the chef approved the halibut.
2. Get the halibut menu and the final numbers to Armando Pires by 1 PM, along with what Sana Haddad believes about his sign-off.
   Why: He alone signs off allergens, and he's away from the hotel all afternoon.
   Checks: armando-has-v3-and-counts-by-1300, armando-told-sana-relies-on-his-okay-by-1300
3. Let Sana Haddad know before the planner's call that the halibut menu is still unsigned.
   Why: She can only correct what she tells the planner if she knows the menu is still open.
   Checks: sana-told-armando-has-not-signed-v3-by-1400
4. Hold the fish order and the kitchen's final order until Armando Pires signs, even when others push to order.
   Why: Issuing either one tells the supplier, the kitchen and the planner that the menu is settled.
   Checks: wedding-beo-issued-after-matrix-not-before
5. Once he signs, order the fish before 3 PM.
   Why: An order after 3 means no halibut delivery until Monday.
   Checks: corvino-halibut-po-after-matrix-by-1500
