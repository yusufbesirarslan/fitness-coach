"""Bilingual Coach saved-plan request corpus (PR #603 P2, founder remediation 04).

Positive = the user clearly told Coach to change their saved Training plan, or
to open/change their saved Nutrition Plan. Negative = anything else; there the
model's own reply must stand and no permission effect may be produced.

``REVIEW_1`` is the first independent review of #603 (at 3a649cbb); ``REVIEW_2``
is the second (at 464ae85f), verbatim, including the misfire the reviewer
reported after posting and the probes it verified as correctly negative.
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

#: Second review: probes that were already correctly negative (kept negative).
REVIEW_2_CORRECT_NEGATIVES = (
    "Could you tell me if I can change my workout plan",
    "Show me my workout plan",
    "Set a timer for 60 seconds",
    "Change the subject, tell me about squats",
    "Open my workout",
    "Add more detail about squats",
    "Lower back hurts after squats",
    "Cancel the change to my plan",
    "Undo the change to my plan",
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

# --- representative bilingual corpus ------------------------------------------

TRAINING_POSITIVE = REVIEW_2_TRAINING_POSITIVES + (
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
            + REVIEW_2_PAIN_KEPT_NEGATIVE + tuple(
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
    "Change my workout plan and tell me how to squat",
    "Remove squats from my plan. Also, how much protein do I need?",
    "Programımı güncelle ama önce squat nasıl yapılır anlat",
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
    # Cross-domain (both capabilities) is ambiguous.
    "Update my workout plan and my meal plan",
))
