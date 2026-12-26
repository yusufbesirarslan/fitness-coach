# Nutrition Plan calculation

The model chooses foods and amounts. The server makes every number, food line
and plan name a user reads (`app/services/nutrition_plan_calculation.py`).

## Rules

1. The daily total is at most 10 % and at most 200 kcal away from the target.
2. It is never below 1,200 kcal (female) or 1,500 kcal (male or not stated).
   A lower target is planned at that minimum. The plan name and the answer's
   `target.value` state the number used; the stored target does not change.
3. Every amount stays inside the limits below. All amounts of a proposed plan
   are moved together towards the target. If that is not enough, the plan is
   refused.
4. Every food shows the state its values are for.
5. A typed-in food has no table row: the model states its values per 100 g.
   They must be possible and agree with each other. Limits: 10-300 g per meal,
   600 g per day.
6. At most two provider calls. The second runs only if no plan passed, the
   first call used one attempt and there is time left; it has one attempt.
7. A plan with the same foods and amounts in every meal as an earlier one is not
   shown again, so an answer can hold one, two or three plans.
8. If no plan passes, the answer is `NUTRITION_PLAN_GENERATION_FAILED` and the
   allowance is released.
9. Coach refuses an edit that takes the day below the minimum, or further below
   it. Raising such a plan and undo stay possible. An unknown day total refuses
   nothing.
10. The name says what the plan was made for ("Plan A, made for 2480 kcal").
    A later Coach edit changes a meal and the totals, not the name.

Some choices cannot reach the range inside these limits (one protein, one carb
and one fat with a high target). They are refused before any provider call; the
server never adds a food that was not chosen. Share of refused choices, male or
not stated: 1+1+1 foods 15 % at 2,000 kcal, 39 % at 2,480, 83 % at 3,200; 2+2+1
foods none at 2,000, 0.3 % at 2,480, 4 % at 3,200.

Such a refused choice does not count against the two AI request limits. It has
its own limit, `REFUSED_FOOD_CHOICE_RATELIMIT` (60 an hour per account), with
the same answer `NUTRITION_PLAN_RATE_LIMITED`. Every request that goes on to the
provider counts against the AI limits, also when no plan comes out.

### A refused food choice

The answer is the ordinary failure plus `reason`, and `add_foods` when a small
addition is enough:

```json
{"error": {
  "code": "NUTRITION_PLAN_GENERATION_FAILED",
  "message": "Plan generation is temporarily unavailable.",
  "retryable": true,
  "request_id": "...",
  "reason": "food_choice_too_small",
  "add_foods": {"proteins": 1, "carbs": 1}
}}
```

- `add_foods` holds `proteins`, `carbs` or both, each a whole number from 1 to 3
  and at most 3 together. A group that needs nothing is left out.
- It is the smallest addition that makes the range reachable whichever foods of
  those groups are then picked. Of several, the one that evens out the two
  groups; on a tie, carbs. The picker's limit of 10 per group holds.
- Without such an addition `add_foods` is missing and `reason` stays.
- Fats are never named. No food name or energy value is in the answer.
- No other failure has a `reason`. The status, the code, the limits and the
  released allowance are the same with and without these fields.
- It says the range can be reached, not that a plan will pass.

Plans saved earlier are read, logged and edited as before and are not rewritten.

## Foods

Values per 100 g and limits in grams of the stated state. The limits are product
values, not medical advice.

| English | Turkish | kcal | Per meal | Per day |
|---|---|---|---|---|
| Chicken Breast (cooked) | Tavuk Göğsü (pişmiş) | 165 | 75-300 | 600 |
| Eggs (boiled) | Yumurta (haşlanmış) | 155 | 50-200 | 400 |
| Tuna (cooked) | Ton Balığı (pişmiş) | 132 | 50-200 | 300 |
| Red Meat (cooked) | Kırmızı Et (pişmiş) | 250 | 75-250 | 400 |
| Yogurt (strained, fat-free) | Yoğurt (süzme, yağsız) | 61 | 100-400 | 1000 |
| Salmon (raw weight) | Somon (çiğ ağırlık) | 208 | 100-250 | 400 |
| Lentils (cooked) | Mercimek (pişmiş) | 116 | 75-400 | 900 |
| Chickpeas (cooked) | Nohut (pişmiş) | 164 | 50-350 | 800 |
| Tofu (raw weight) | Tofu (çiğ ağırlık) | 76 | 75-300 | 600 |
| Quinoa (cooked) | Kinoa (pişmiş) | 120 | 75-400 | 1000 |
| Edamame (cooked) | Edamame (pişmiş) | 121 | 50-250 | 400 |
| Oats (dry) | Yulaf Ezmesi (kuru) | 389 | 30-150 | 300 |
| Rice (cooked) | Pirinç (pişmiş) | 130 | 75-450 | 1400 |
| Bulgur (cooked) | Bulgur (pişmiş) | 83 | 75-450 | 1400 |
| Sweet Potato (raw weight) | Tatlı Patates (çiğ ağırlık) | 86 | 100-450 | 1200 |
| Whole Wheat Bread (as sold) | Tam Buğday Ekmeği (satıldığı gibi) | 247 | 25-200 | 500 |
| Banana (raw, peeled) | Muz (çiğ, soyulmuş) | 89 | 60-250 | 500 |
| Apple (raw) | Elma (çiğ) | 52 | 100-250 | 500 |
| Olive Oil (as sold) | Zeytinyağı (satıldığı gibi) | 884 | 5-30 | 80 |
| Avocado (raw, flesh only) | Avokado (çiğ, yenen kısmı) | 160 | 40-200 | 300 |
| Almonds (raw, shelled) | Badem (çiğ, kabuksuz) | 579 | 10-50 | 120 |
| Walnuts (raw, shelled) | Ceviz (çiğ, kabuksuz) | 654 | 10-50 | 100 |
| Hazelnuts (raw, shelled) | Fındık (çiğ, kabuksuz) | 628 | 10-50 | 100 |
