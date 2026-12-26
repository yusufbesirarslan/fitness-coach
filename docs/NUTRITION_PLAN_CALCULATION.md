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
7. If no plan passes, the answer is `NUTRITION_PLAN_GENERATION_FAILED` and the
   allowance is released.
8. Coach refuses an edit that takes the day below the minimum, or further below
   it. Raising such a plan and undo stay possible. An unknown day total refuses
   nothing.

Plans saved earlier are read, logged and edited as before and are not rewritten.

## Foods

Values per 100 g and limits in grams of the stated state. The limits are product
values, not medical advice.

| English | Turkish | kcal | Per meal | Per day |
|---|---|---|---|---|
| Chicken Breast (cooked) | Tavuk Göğsü (pişmiş) | 165 | 75-250 | 500 |
| Eggs (boiled) | Yumurta (haşlanmış) | 155 | 50-200 | 300 |
| Tuna (cooked) | Ton Balığı (pişmiş) | 132 | 50-200 | 300 |
| Red Meat (cooked) | Kırmızı Et (pişmiş) | 250 | 75-250 | 400 |
| Yogurt (strained, fat-free) | Yoğurt (süzme, yağsız) | 61 | 100-400 | 800 |
| Salmon (raw) | Somon (çiğ) | 208 | 100-250 | 400 |
| Lentils (cooked) | Mercimek (pişmiş) | 116 | 75-350 | 700 |
| Chickpeas (cooked) | Nohut (pişmiş) | 164 | 50-300 | 600 |
| Tofu (raw) | Tofu (çiğ) | 76 | 75-300 | 600 |
| Quinoa (cooked) | Kinoa (pişmiş) | 120 | 75-350 | 800 |
| Edamame (cooked) | Edamame (pişmiş) | 121 | 50-250 | 400 |
| Oats (dry) | Yulaf Ezmesi (kuru) | 389 | 30-150 | 250 |
| Rice (cooked) | Pirinç (pişmiş) | 130 | 75-400 | 1000 |
| Bulgur (cooked) | Bulgur (pişmiş) | 83 | 75-400 | 1000 |
| Sweet Potato (raw) | Tatlı Patates (çiğ) | 86 | 100-400 | 800 |
| Whole Wheat Bread (as sold) | Tam Buğday Ekmeği (satıldığı gibi) | 247 | 25-200 | 400 |
| Banana (raw, peeled) | Muz (çiğ, soyulmuş) | 89 | 60-250 | 400 |
| Apple (raw) | Elma (çiğ) | 52 | 100-250 | 500 |
| Olive Oil (as sold) | Zeytinyağı (satıldığı gibi) | 884 | 5-30 | 60 |
| Avocado (raw, flesh only) | Avokado (çiğ, yenen kısmı) | 160 | 40-200 | 300 |
| Almonds (raw, shelled) | Badem (çiğ, kabuksuz) | 579 | 10-50 | 80 |
| Walnuts (raw, shelled) | Ceviz (çiğ, kabuksuz) | 654 | 10-50 | 80 |
| Hazelnuts (raw, shelled) | Fındık (çiğ, kabuksuz) | 628 | 10-50 | 80 |
