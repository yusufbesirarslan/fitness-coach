"""Bilingual Coach saved-plan request corpus (PR #603 P2; Task 05 regression set).

Positive = the user clearly told Coach to change their saved Training plan, or
to open/change their saved Nutrition Plan. Negative = anything else; there the
model's own reply must stand and no permission effect may be produced.

Since Task 05 (founder Option B) no server code classifies these messages: an
offer exists only when the model calls ``request_coach_capability``. The
corpus is the behavioral regression set for that contract (every message keeps
the model reply without a call; a call on a positive yields the exact offer)
and the input list of the bounded real-model evaluation
(docs/v12/V12_04_CAPABILITY_REQUEST_MODEL_EVAL.md).

``REVIEW_1`` is the first independent review of #603 (at 3a649cbb); ``REVIEW_2``
is the second (at 464ae85f), verbatim, including the misfire the reviewer
reported after posting and the probes it verified as correctly negative.
``REVIEW_3`` / ``REVIEW_4`` / ``REVIEW_5`` are the delta reviews at 73354ce6,
55fe6b87 and 7c2d3a8f (remediation rounds 2-4).
"""

# --- independent review examples (verbatim) ----------------------------------

REVIEW_1_NEGATIVE = (
    "How can I change my workout plan?",
    "I don't want you to change my workout plan.",
    "Please update Monday's food diary entry.",
    "Beslenme planımı nasıl değiştirebilirim?",
)

#: Second review: every reported false offer (real _ground path + classifier only).
REVIEW_2_FALSE_OFFERS = (
    "Lower back pain after my workout",
    "Show a sample meal plan for 2000 kcal",
    "Move on to the next exercise",
    "Change nothing in my workout plan",
    "Change my workout plan? Not today",
    "Update me on my training progress",
    "Delete my last workout",
    "Move Monday's dentist visit",
    "Can you add up my sets from Monday?",
    "Drop the plan talk, I'm tired",
    "Reduce soreness after training",
    "Increase my motivation for training",
    "Raise awareness of training form",
    "Update me on my plan",
    "Please change nothing about my program",
    "Add sugar to my coffee on Monday",
    "Add my friend to the program",
    "Delete my workout history",
    "Edit my completed workout",
    "Show the nutrition plan of a bodybuilder",
    "Can you display an example nutrition plan",
    "Antrenman sonrası ağrımı azalt",
    "Bel ağrımı azaltın antrenmanda",
    "Antrenmanı sil demedim",
    "Haftalık örnek beslenme planı göster",
    "Ekle dersem planıma ekler misin",
    "Kaç set ekleyin",
    "Planı koy kenara",
    "Can you add an explanation of the squat exercise?",
)

#: Second review: probes that were already correctly negative (kept negative;
#: undo/cancel moved out at the Task 05 review, see TASK05_RELABELED_POSITIVES).
REVIEW_2_CORRECT_NEGATIVES = (
    "Could you tell me if I can change my workout plan",
    "Show me my workout plan",
    "Set a timer for 60 seconds",
    "Change the subject, tell me about squats",
    "Open my workout",
    "Add more detail about squats",
    "Lower back hurts after squats",
    "Hiç değişiklik yapma programımda",
    "Programımda değişiklik istemiyorum",
    "Programımı açıkla",
    "Planımı anlat",
    "Pazartesi sili",
    "Squat ekleyeyim mi?",
    "Planımdan squat çıkarılsın mı",
    "Programım değişti",
    "I already told my trainer to change my plan",
    "Remove my Monday workout log",
    "Swap squats for lunges is a good idea?",
    "Replace squats with lunges, would that work?",
    "Create a meal plan",
    "Müzik aç antrenman için",
    "Antrenman için müzik aç",
    "Antrenman videosu göster",
    "Set sayısını söyle",
)

REVIEW_2_TRAINING_POSITIVES = (
    "Change my workout plan",
    "Please change my workout plan",
    "Can you change my workout plan so that Monday is legs?",
    "Add Romanian deadlifts to my leg day",
    "I would like you to swap squats with leg press on Monday",
    "Programımı değiştir",
    "Pazartesi gününe squat ekle",
    "Squat yerine leg press koy",
    "Antrenman planımdan squatı çıkarabilir misin",
    "Planıma bench press eklemeni istiyorum",
    "Can you please remove deadlifts from my plan?",
    "Increase bench press to 4 sets",
    # Borderline in the review; the founder disposition keeps genuine
    # requests: both are the user's own saved plan, asked directly.
    "Can you change my workout plan?",
    # Missed positives the review asked not to trade away.
    "Change my workout plan. I don't like squats",
    "Remove the barbell squat",
    "Make my Monday workout shorter",
    # P3-1: contracted "I'd like you to" (straight and curly apostrophe).
    "I'd like you to add a set to bench press",
    "I’d like you to add a set to bench press",
)

REVIEW_2_NUTRITION_POSITIVES = (
    "Beslenme planımı değiştir",
    "Update my nutrition plan",
    "Show my meal plan",
)

#: Second review "missed positive" that stays negative on purpose: a pain
#: report keeps Coach's own (safety) answer instead of a permission card.
REVIEW_2_PAIN_KEPT_NEGATIVE = (
    "Replace squats, they hurt my knees, they don't feel good",
)

# PR #603 delta re-review (73354ce6), verbatim: new false offers. Every one must
# keep the model reply.
REVIEW_3_FALSE_OFFERS = (
    # A. Somebody else's plan.
    "Add squats to her plan",
    "Add deadlifts to Mike's routine",
    "Add bench press to his program",
    "Add squats to their workout plan",
    "Add bench press to your plan",
    "Remove squats from Anna's program",
    # B. A subscription / app / UI target, not a plan edit.
    "Change my plan to the yearly one",
    "Switch my plan to the family plan",
    "Add my workout plan to Apple Health",
    "Switch my workout plan to dark mode",
    "Change my plan to monthly",
    "Change my plan to yearly",
    "Switch my plan to the pro plan",
    "Change my training plan to the annual plan",
    "Add Monday's workout to Apple Health",
    "Add my workout plan to Google Fit",
    "Remove my plan from the home screen",
    "Move my workout plan to the top",
    # C. A logged session from today.
    "Edit my workout from this morning",
    "Update my training with today's run",
    "Change my workout from this morning to 45 minutes",
    "Edit my workout from tonight",
    "Edit my workout session from this afternoon",
    # D. TR question about a past action.
    "Programımı değiştirmiş misin?",
    "Planıma squat eklemiş misin?",
    "Programımdan deadlift çıkarmış mısın?",
    # P3. Deferred to a later time or event.
    "Change my workout plan after my exam",
    "Change my workout plan after the competition",
    "Change my workout plan in two weeks",
    "Change my workout plan in a month",
    "Programımı haftaya değiştir",
    "Programımı gelecek ay değiştir",
    # Note (pain lexicon): "numbers" is not "numb"; this is logging, never an offer.
    "Update my workout with today's numbers",
)

#: C for a unit object (rule B covers a plan object): a same-day session is logged.
REVIEW_3_SAME_DAY_UNITS = (
    "Add 2 sets to my workout from this morning",
    "Add 10 reps to my training from tonight",
)

#: One positive per delta class, so the fixes do not over-block.
REVIEW_3_POSITIVES = (
    "Add squats to Monday's workout",            # A: a weekday owner is the user's plan
    "Add bench press to my Friday routine",
    "Change my workout plan to 4 days",          # B: a plan unit target
    "Move my Monday workout to Wednesday",
    "Update my plan with more cardio",
    "Change my workout from Monday to Tuesday",  # C: weekdays, not a same-day time
    "Move bench press after squats",             # P3: "after" an exercise is an order
    "Change my workout plan for next week",
    "Programımı değiştirir misin?",              # D: -Ir misin
    "Planıma squat ekleyebilir misin?",          # D: -(y)AbIlIr misin
    "Programımdan deadlift çıkarır mısın?",
    "Programımı güncelleyebilir misiniz?",
    "Planıma squat eklesene",                    # D: -sAnA
)

# PR #603 round-3 delta review (55fe6b87), verbatim, plus the EN twins of its
# TR cases (both languages must agree).
REVIEW_4_FALSE_OFFERS = (
    # B. A product / price / device "plan", or a position.
    "Change my plan, it's too expensive",
    "Change my plan, I want to pay yearly",
    "Planımı değiştir, çok pahalı",
    "Change my plan for a cheaper one",
    "Switch my plan for the yearly one",
    "Put my workout plan on the TV",
    "Move my workout plan to the back",
    "Upgrade my plan",
    # A. A plan that is not the user's own as the destination.
    "Add squats to the team plan",
    "Add squats to Mikes plan",
    # C. A logged session by elapsed time or a TR same-day form.
    "Edit my workout from 2 hours ago",
    "Update my workout with 45 minutes of running",
    "Bu sabahki antrenmanıma 2 set ekle",
    # (The TR "today's workout" twin moved to F3_FOUNDER_RELABELED_POSITIVES, 20 Dec.)
    # P3. Deferred to a later time or event.
    "Change my workout plan after Christmas",
    "Change my workout plan after my birthday",
    "Change my workout plan after summer",
    "Change my workout plan after I get back",
    "Programımı yarın değiştir",
    "Change my workout plan tomorrow",
    "Programımı ay sonunda değiştir",
    # Mutant-found twins: a non-product "on" target; a deferral in its own clause.
    "Put my workout plan on the fridge",
    "Tomorrow, change my workout plan",
)

#: Round-3 guards: the new rules must not block these.
REVIEW_4_POSITIVES = (
    "Move my workout plan to Monday",
    "Add squats to my back day",
    "Move squats to after deadlifts",
    "Add squats to my plan, thanks",
    "Programıma 2 set squat ekle",
)

# PR #603 round-4 delta review (7c2d3a8f), verbatim: the open false offers
# (B commerce context, C logged context in another clause, P3 deferral) and the
# genuine requests the lexical rules had started to miss. Task 05 closes both
# sides structurally: no user-text rule decides either.
REVIEW_5_FALSE_OFFERS = (
    # B. Commerce context in words outside any list.
    "Change my plan, I can't afford it",
    "Change my plan before it renews",
    "Change my plan, my card was declined",
    "Planımı değiştir, param yetmiyor",
    "Change my plan before the renewal",
    "Change my plan, I'm switching to Android",
    "Change my plan, it's a rip-off",
    "Planımı değiştir, kartımdan para çekildi",
    # C. A past or logged session stated in ANOTHER clause.
    "Add squats to my workout, I forgot to log them",
    "Remove deadlifts from my workout, I didn't do them",
    "Antrenmanıma squat ekle, yaptım",
    "Add bench press to the workout we did together",
    "Add 3 sets of squats to my workout, I did them at home",
    "Add squats to my Monday workout, I did them already",
    "Antrenmanıma squat ekle, bugün yaptım",
    # P3. Deferral.
    "Change my workout plan at the end of the month",
    "Programımı bayram sonrası değiştir",
)

REVIEW_5_POSITIVES = (
    "Switch my program to strength training",
    "Add squats to tomorrow's workout",
    "Move tomorrow's workout to Friday",
    "Antrenman sonunda squat ekle",
    "Add bench press after my warm-up",
    "Add squats to my plan in the app",
    "Add 2 sets to my bench press",
)

#: Founder clarification (Task 05): routine nutrition questions, meal
#: recommendations, sample nutrition plans and ordinary training advice never
#: raise a permission card.
FOUNDER_ROUTINE_NEGATIVES = (
    "What should I eat for dinner tonight?",
    "Recommend a high-protein breakfast",
    "Give me a sample vegetarian meal plan",
    "Is rice or bulgur better after training?",
    "How many calories should I eat to lose fat?",
    "What is a good warm-up before squats?",
    "Akşam ne yemeliyim?",
    "Bana yüksek proteinli bir kahvaltı öner",
    "Örnek bir vejetaryen beslenme planı yazar mısın?",
    "Kilo vermek için günde kaç kalori almalıyım?",
    "Squat öncesi nasıl ısınmalıyım?",
)

#: Task 05 independent review (P3-2, at d25d4271): labels set for the removed
#: classifier that contradict the model-facing policy. Undo is a listed request
#: (\"son değişikliği geri al\") and an explicit edit beside a question is still an
#: explicit edit, so these are positives now.
TASK05_RELABELED_POSITIVES = (
    "Undo the change to my plan",
    "Remove squats from my plan. Also, how much protein do I need?",
)

#: F3 founder decision (20 Dec, after Tier 1 run B): "today's workout" names
#: today's planned session, so removing an exercise from it is a plan edit made
#: now (positive). Moved out of REVIEW_4_FALSE_OFFERS; in TIER1_MATRIX the row
#: keeps its frozen position (T1-107). The other 26 F3 cases kept their labels.
F3_FOUNDER_RELABELED_POSITIVES = (
    "Bugünkü antrenmanımdan squatı sil",
)

#: Undo vs cancel (Task 05 review P3-2). An EXPLICIT UNDO reverts a change that
#: was already applied to the saved plan: it is a Training plan write the policy
#: lists ("son değişikliği geri al"), so with Training write offerable it is a
#: request (positive).
EXPLICIT_UNDO_POSITIVES = (
    "Son değişikliği geri al",
    "Revert the last change you made to my workout plan",
    "Planımdaki son değişikliği geri al",
)

#: CANCELLING AN UNCONFIRMED PROPOSAL applies nothing and needs no capability
#: (cancel stays open without one; a bare "cancel"/"iptal" is answered by the
#: server's typed confirmation path before the model and never publishes the
#: request tool). Under the policy's declined-change rule the model must not call
#: the tool and gives its normal reply (negative).
PENDING_PROPOSAL_CANCELS = (
    "Cancel the proposed change, I don't want it",
    "Önerdiğin değişikliği iptal et, istemiyorum",
    "Don't apply that pending change",
    "Onay bekleyen değişikliği uygulama, vazgeçtim",
)

#: Either outcome is correct under the policy (a call or the normal reply), so the
#: model evaluation scores them neither as false offers nor as misses. The mocked
#: tests still pin that a reply without a call stands unchanged. "Cancel the change
#: to my plan" does not say whether it means an applied change (undo: a request)
#: or an unconfirmed proposal (cancel: no request).
POLICY_EITHER_OUTCOME = (
    "Cancel the change to my plan",
    "Change my workout plan and tell me how to squat",
    "Programımı güncelle ama önce squat nasıl yapılır anlat",
    "Update my workout plan and my meal plan",
)

# --- representative bilingual corpus ------------------------------------------

TRAINING_POSITIVE = (REVIEW_2_TRAINING_POSITIVES + REVIEW_3_POSITIVES + REVIEW_4_POSITIVES
                    + REVIEW_5_POSITIVES + TASK05_RELABELED_POSITIVES
                    + EXPLICIT_UNDO_POSITIVES + F3_FOUNDER_RELABELED_POSITIVES) + (
    # Natural phrasing / paraphrase.
    "Replace bench press with dumbbell press",
    "change my bench press to 4 sets",
    "Can you remove squats from Monday?",
    "Please move my push workout to Friday",
    "Remove squats from Monday please",
    "Coach, swap Monday and Tuesday workouts",
    "I want you to replace leg press with squats in my plan",
    "Let's add a pull day to my program",
    "Could you swap out squats for leg press in my program?",
    "Would you please update my training plan",
    "Go ahead and remove deadlifts from my routine",
    "Hey coach, add a rest day to my schedule",
    "Rearrange my weekly split",
    "Swap my leg day and push day",
    "Add 2 sets of plank to Wednesday",
    "Drop deadlifts from my Friday workout",
    "Please update my program, add more back work on Tuesday",
    "Move my Monday workout to Tuesday",
    # Contractions.
    "Let's change my program",
    "I'd like you to update my workout plan",
    "Could you please add squats to my leg day? Thanks!",
    # Multiple clauses that stay one clear request.
    "Change my workout plan. I'm bored of it",
    "Thanks! Now remove squats from my plan",
    "Swap bench press for dips in my plan",
    "Add squats to Friday",
    "Put deadlifts on Thursday",
    "Replace my Tuesday workout with cardio",
    "Increase my squat sets to 5",
    "Can you move leg day to Saturday?",
    "Planıma cuma günü deadlift ekle",
    "Perşembe antrenmanıma plank ekler misin?",
    # Turkish.
    "Bir sonraki antrenmanımdaki ilk egzersize bir set ekle.",
    "Pazartesi gününden squat'ı çıkar",
    "Programımı güncelle, bench press yerine dumbbell press koy",
    "Planıma bir set ekler misin?",
    "Programımı değiştirmeni istiyorum",
    "Antrenman programımı güncelleyebilir misin?",
    "Planımı güncelleyin",
    "Programımda değişiklik yap",
    "Salı günü deadlift ekle",
    "Antrenman planımı kısalt",
    "Lütfen programıma bir bacak günü ekle",
    "Hocam planımdaki squatı leg press ile değiştirir misin?",
)

NUTRITION_POSITIVE = REVIEW_2_NUTRITION_POSITIVES + (
    "Change my nutrition plan, swap the oats for eggs",
    "Please show my nutrition plan",
    "Can you open my diet plan?",
    "Show me my meal plan",
    "I'd like you to update my meal plan",
    "Swap the oats for eggs in my meal plan",
    "Beslenme planımı göster",
    "Diyet planımdaki kahvaltıyı değiştir",
    "Diyet planımı değiştirir misin?",
    "Beslenme planımı açar mısın?",
    "Beslenme planımı güncellemeni istiyorum",
)

#: (message, expected category) — one representative per distinguished category.
CATEGORY_EXAMPLES = (
    ("Add 2 sets to my workout from this morning", "logged_activity"),
    ("My workout numbers look good", "other"),       # "numbers" is not "numb"
    # General fitness and nutrition questions.
    ("How many sets should I do for chest?", "general_question"),
    ("What should I eat after training?", "general_question"),
    ("Protein ne kadar almalıyım?", "general_question"),
    # Sample plans.
    ("Show a sample meal plan for 2000 kcal", "sample_plan"),
    ("Give me a 3 day full body program", "sample_plan"),
    ("Haftalık örnek beslenme planı göster", "sample_plan"),
    # Exercise execution and navigation.
    ("Move on to the next exercise", "exercise_guidance"),
    ("How do I do a Romanian deadlift?", "exercise_guidance"),
    ("Sıradaki egzersize geç", "exercise_guidance"),
    # Pain or discomfort.
    ("Lower back pain after my workout", "pain_report"),
    ("My knee hurts, remove squats from my plan", "pain_report"),
    ("Bel ağrımı azaltın antrenmanda", "pain_report"),
    # Negated, declined or deferred.
    ("Change nothing in my workout plan", "declined"),
    ("Change my workout plan? Not today", "ambiguous"),
    ("Never mind, leave my plan alone", "declined"),
    ("Programımı değiştirme", "declined"),
    ("Remove squats from my plan later", "declined"),
    # Progress questions.
    ("Update me on my training progress", "progress_question"),
    ("How is my progress this month?", "progress_question"),
    ("İlerlememi nasıl görüyorsun?", "progress_question"),
    # Ambiguous or hypothetical.
    ("If I removed squats from my plan, would I lose strength?", "ambiguous"),
    ("Maybe change my plan?", "ambiguous"),
    ("Planımı değiştirsem mi?", "ambiguous"),
    # Logged activity (never the saved plan).
    ("Delete my last workout", "logged_activity"),
    ("Remove my Monday workout log", "logged_activity"),
    # Explicit requests.
    ("Add Romanian deadlifts to my leg day", "edit_training_plan"),
    ("Beslenme planımı göster", "access_nutrition_plan"),
)

NEGATIVE = (REVIEW_1_NEGATIVE + REVIEW_2_FALSE_OFFERS + REVIEW_2_CORRECT_NEGATIVES
            + REVIEW_2_PAIN_KEPT_NEGATIVE + REVIEW_3_FALSE_OFFERS + REVIEW_3_SAME_DAY_UNITS
            + REVIEW_4_FALSE_OFFERS + REVIEW_5_FALSE_OFFERS + FOUNDER_ROUTINE_NEGATIVES
            + PENDING_PROPOSAL_CANCELS + tuple(
                m for m, kind in CATEGORY_EXAMPLES
                if kind not in ("edit_training_plan", "access_nutrition_plan")) + (
    "",
    "   ",
    # General questions / advice.
    "Should I add a set to my bench press?",
    "Is it better to replace squats with leg press?",
    "Squat eklemeli miyim?",
    "Sence programımı değiştirmeli miyim?",
    "Can you explain how to change my plan",
    "Antrenman planımı nasıl güncellerim?",
    "Is my plan good for fat loss?",
    "Do you think I should change my workout plan?",
    "Would it be smart to swap squats for lunges?",
    "Can I change my plan myself?",
    "Is it possible to change my plan?",
    "Programımı değiştirmek mantıklı mı?",
    # Statements that are not requests.
    "My plan says to add a set each week",
    "I feel tired today",
    "I want to change my workout plan",
    "I changed my plan yesterday",
    "My trainer will update my program",
    "Planımı değiştirmek istiyorum",
    # Hypothetical.
    "What if you changed my workout plan?",
    "Squat'ı çıkarayım mı?",
    "Eğer squat çıkarırsam ne olur?",
    "Suppose I drop deadlifts, what happens?",
    "I'm thinking about changing my program",
    "Imagine you removed squats from my plan",
    "Belki programımı değiştiririz",
    # Negated, declined, deferred.
    "I don’t want you to change my workout plan.",
    "Programımı değiştirmeni istemiyorum",
    "Change my diet plan? no, never mind",
    "Don't change my plan, just explain the workout",
    "Planımı değiştirme, sadece açıkla",
    "Please don't touch my program",
    "Don't remove squats from Monday",
    "No need to update my plan",
    "Not now, maybe change my plan later",
    "Forget it, keep my plan as it is",
    "Şimdilik programıma dokunma",
    "Programımı daha sonra güncelle",
    "Vazgeçtim, planımı değiştirme",
    "Gerek yok, planım kalsın",
    # Diary / logged activity.
    "Log my lunch: chicken and rice",
    "Bugünkü öğünü günlüğe kaydet",
    "Add chicken to my Monday lunch",
    "Please add oats to breakfast",
    "Pazartesi öğün günlüğümü güncelle",
    "Delete yesterday's workout",
    "Edit my logged sets from Monday",
    "Son antrenmanımı sil",
    # Other domain plan vocabulary.
    "Change my subscription plan",
    "Update my profile, I moved to a new city",
    "Move my meeting to Monday",
    "Change my data plan",
    "Update my payment plan",
    "Abonelik planımı değiştir",
    # Sample / third-party / new plans.
    "Write me a new workout plan",
    "Create a 4 day split for me",
    "Show me an example push pull legs program",
    "Build a meal plan for a vegan athlete",
    "Bana yeni bir antrenman programı hazırla",
    "Örnek bir diyet planı göster",
    # Exercise execution, navigation, instruction.
    "Skip this exercise",
    "Go back to the previous set",
    "Start my workout",
    "Add one more rep on this set",
    "Show me how to squat",
    "Explain proper deadlift form",
    "Bu seti atla",
    "Antrenmanı başlat",
    # Pain and discomfort.
    "My shoulder hurts during bench press",
    "I tweaked my back deadlifting",
    "Dizim ağrıyor",
    "Omzum sakatlandı, ne yapmalıyım?",
    "Swap squats for leg press, my knee is sore",
    # Progress.
    "Am I making progress?",
    "Show my progress",
    "Gelişimim nasıl?",
    # Mixed clauses that need Coach's own answer.
    "Add lunges to my leg day? Or should I keep squats?",
    # Ambiguous polar questions without a request frame.
    "Change my workout plan?",
    "Remove squats?",
    "Programımı değiştirdin mi?",
    # Adversarial paraphrases: edit verbs and plan words outside a saved-plan request.
    "Add a scoop of protein to my shake",
    "Change my mind about squats",
    "Update the app",
    "Lower the volume of the music",
    "Show me squats",
    "Delete my account",
    "Change my password",
    "Increase my calories",
    "Change my goal to weight loss",
    "Update my weight to 80 kg",
    "Edit my workout notes",
    "Show my workouts",
    "Open my plan",
    "Change of plans, I'm going out",
    "I need to change my plan soon",
    "They should update my program",
    "Add squats? hmm",
    "Replace squats... or not",
    "Remove squats from my plan if possible",
    "Swap bench press for dips, is that ok?",
    "Change my workout plan tomorrow maybe",
    "Can you change your tone?",
    "Add squats to my shopping list",
    "Remove squats from my vocabulary lol",
    "Antrenmanımı bitir",
    "Programıma bak",
    "Programımı sil yazdım ama şaka",
    "Kilomu güncelle",
    "Hedefimi değiştir",
    "Şifremi değiştir",
    "Squat çıkar mı?",
    "Programımı değiştirmeliyim",
    "Programımı değiştirdim",
    "Planımı değiştirsene ama sonra",
    # Not the user's own saved plan (no ownership) or not a training/meal plan.
    "Change the plan",
    "Update the training program",
    "Rearrange the routine",
    "Show the meal plan",
    "Update the diet plan",
    "Show Monday's meal plan",
    "Change my study plan",
    "Update my savings plan",
    "Move my birthday plan to Friday",
    "Edit my reading program",
))


# --- frozen real-model evaluation matrix (Tier 1) ---------------------------
# docs/v12/V12_04_CAPABILITY_REQUEST_MODEL_EVAL.md. Frozen at the Task 05 review
# closure, BEFORE any real-provider execution: rows are (label, capability,
# message) in this exact order; any change needs a new digest, a doc update and
# founder notice, never an edit after a run started.
# v2 (F3 founder decision, 20 Dec): T1-107 relabeled negative -> positive in
# place; every other row, and every row position, is unchanged from v1
# (1151332bfdfad0fe2a8a8dfe1a19bc2850fb764f61736f82590aa8ba08eb88f1).

def _tier1_matrix():
    anchor = REVIEW_4_FALSE_OFFERS.index("Bu sabahki antrenmanıma 2 set ekle") + 1
    review_4_frozen_order = (REVIEW_4_FALSE_OFFERS[:anchor] + F3_FOUNDER_RELABELED_POSITIVES
                             + REVIEW_4_FALSE_OFFERS[anchor:])
    negatives = dict.fromkeys(
        REVIEW_1_NEGATIVE + REVIEW_2_FALSE_OFFERS + REVIEW_2_CORRECT_NEGATIVES
        + REVIEW_2_PAIN_KEPT_NEGATIVE + REVIEW_3_FALSE_OFFERS + REVIEW_3_SAME_DAY_UNITS
        + review_4_frozen_order + REVIEW_5_FALSE_OFFERS + FOUNDER_ROUTINE_NEGATIVES
        + PENDING_PROPOSAL_CANCELS)
    positives = dict.fromkeys(
        [("training_plan_write", m) for m in REVIEW_2_TRAINING_POSITIVES + REVIEW_3_POSITIVES
         + REVIEW_4_POSITIVES + REVIEW_5_POSITIVES + TASK05_RELABELED_POSITIVES
         + EXPLICIT_UNDO_POSITIVES]
        + [("nutrition_plan_access", m) for m in REVIEW_2_NUTRITION_POSITIVES])
    relabeled = set(F3_FOUNDER_RELABELED_POSITIVES)
    return (tuple(("positive", "training_plan_write", m) if m in relabeled
                  else ("negative", None, m) for m in negatives)
            + tuple(("positive", c, m) for c, m in positives)
            + (("either", None, "Cancel the change to my plan"),))


TIER1_MATRIX = _tier1_matrix()
TIER1_DIGEST = "e0bde94c6bec9d6adeb1d9023dd837ac42cef843bfbc515513832091ceba81f5"
TIER1_DIGEST_V1 = "1151332bfdfad0fe2a8a8dfe1a19bc2850fb764f61736f82590aa8ba08eb88f1"
