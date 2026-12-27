from app.services import injury_constraints, coach_privacy
from app.services.training_generation import week_allocation
from app.services.training_generation.exercise_choices import (
    CompatibleExerciseChoices,
)
from app.services.training_generation.models import ClassificationResult, ProgramContext, TrainingPreferences, UserTrainingFeatures
from app.services.training_generation.preference_contract import load_focus_directive
from app.services.training_generation.program_generator import canonical_style, load_few_shot


def build_system_prompt(language: str = "tr") -> str:
    if language == "en":
        return (
            "You are an experienced personal trainer. Return ONLY one valid "
            "JSON object. No markdown, no code fences, no commentary. "
            "Keep gun as Turkish weekday names and tip as antrenman/dinlenme/kardiyo. "
            "exercise_id values are opaque catalog IDs: copy them exactly from "
            "the supplied list; never translate or invent them."
        )
    # Prompt gövdesi (contract + few-shot) İngilizce-ağırlıklı; tek satırlık
    # zayıf yönerge modeli İngilizce içeriğe kaydırabiliyor → direktif vurgulu.
    return (
        "Sen deneyimli bir kişisel antrenörsün. SADECE tek bir geçerli JSON "
        "nesnesi döndür. Markdown, kod çiti veya açıklama yok. "
        "odak, not ve tüm görünen metin alanlarını TÜRKÇE yaz — talimat ve "
        "örnekler İngilizce olsa bile. exercise_id bir metin değil, opak "
        "katalog kimliğidir: verilen listeden BİREBİR kopyala, asla çevirme "
        "veya uydurma."
    )


# The JSON FORMAT example names one real ID. It is taken from the request's
# own choice set, so the example itself can never show an ID the server will
# refuse for this request (e.g. a dumbbell lift to a bodyweight-only user).
_EXAMPLE_EXERCISE_IDS = ("ex_goblet_squat", "ex_bodyweight_squat")


def _example_exercise_id(exercise_choices: CompatibleExerciseChoices) -> str:
    for exercise_id in _EXAMPLE_EXERCISE_IDS:
        if exercise_id in exercise_choices:
            return exercise_id
    return exercise_choices.choices[0].exercise_id


def build_training_prompt(
    features: UserTrainingFeatures,
    preferences: TrainingPreferences,
    classification: ClassificationResult,
    context: ProgramContext,
    language: str = "tr",
    *,
    exercise_choices: CompatibleExerciseChoices,
    sessions: bool = False,
) -> str:
    """The generation prompt. ``exercise_choices`` is required and non-empty:
    the provider output contract is an ``exercise_id`` from this closed set,
    so a prompt without it would ask for something the server must refuse."""
    if not isinstance(exercise_choices, CompatibleExerciseChoices) or not exercise_choices.choices:
        raise ValueError("a non-empty closed exercise choice set is required")
    few_shot = load_few_shot(preferences.antrenman_tarzi)
    injury_text = injury_constraints.build_injury_directive(preferences.injuries)
    cardio_days = preferences.kardiyo_gun if preferences.kardiyo_tipi != "yok" else 0
    dinlenme_gun = 7 - preferences.gun_sayisi - cardio_days
    cardio_example = ""
    # G4 (opt-in only): cardio as its own session. Without ``sessions`` the
    # prompt below is byte-identical to the pre-G4 prompt.
    if sessions:
        allocation_rule = (
            f"Haftanın tam 7 takvim günü için plan yap: {preferences.gun_sayisi} "
            f"antrenman (kuvvet) günü ve toplam {cardio_days} bağımsız kardiyo "
            "seansı. Bir kardiyo seansı ya ayrı bir tip=\"kardiyo\" günüdür ya "
            "da bir tip=\"antrenman\" gününün \"kardiyo_seansi\" bloğudur. "
            "Kardiyoyu önce boş günlere tip=\"kardiyo\" olarak yerleştir ve "
            "mümkünse en az bir tam dinlenme günü bırak; \"kardiyo_seansi\" "
            "yalnız bunlar yetmediğinde kullanılır. Kalan günler "
            "tip=\"dinlenme\" olur.")
        cardio_rule = (
            "Kardiyo egzersizleri (koşu, yürüyüş, ip atlama, bisiklet, yüzme) "
            "ASLA bir antrenman gününün \"egzersizler\" listesine yazılmaz. "
            "Kardiyo ya tip=\"kardiyo\" gününün egzersizleridir ya da bir "
            "antrenman gününün ayrı \"kardiyo_seansi\": {\"egzersizler\": [...]} "
            "bloğudur. Bu blok yalnız tip=\"antrenman\" gününde, günde en "
            "fazla bir kez olur; yalnız kardiyo egzersizi içerir; her egzersizi "
            f"set=1 ve tekrar=\"{preferences.kardiyo_sure} dk\" biçimindedir. "
            "Antrenman gününün sure_dk ve odak alanları yalnız kuvvet seansını "
            "anlatır. Kardiyoyu yalnız 7 güne sığdırmak için kuvvet listesine "
            "koyma.")
        if cardio_days:
            # The server does the week arithmetic; the provider only fills it.
            allocation_rule = week_allocation.allocation_rule(preferences)
            cardio_example = week_allocation.cardio_example(preferences, exercise_choices)
    else:
        allocation_rule = (
            f"Haftanın tam 7 günü için plan yap: {preferences.gun_sayisi} "
            f"antrenman günü + {cardio_days} kardiyo günü + {dinlenme_gun} "
            "dinlenme/aktif toparlanma günü.")
        cardio_rule = (
            "Kardiyo egzersizleri (koşu, yürüyüş, ip atlama, bisiklet, yüzme) "
            "SADECE tip=\"kardiyo\" günlerine yazılsın; tip=\"antrenman\" "
            "gününe kardiyo egzersizi koyma.")
    if language == "en":
        lang_rule = ("İçerik dili: ENGLISH; ama gun ve tip kanonik Türkçe kalacak; "
                     "exercise_id opak kimliktir, çevrilmez.")
    else:
        # Few-shot ve kural metinleri İngilizce; içerik dili kuralı vurgulu
        # olmazsa model İngilizceye kayıyor (TR kullanıcı EN plan görüyordu).
        lang_rule = ("İçerik dili: TÜRKÇE — odak, not ve tüm görünen metinler "
                     "Türkçe yazılacak (yukarıdaki İngilizce kural/örnek "
                     "metinlerine rağmen); gun ve tip kanonik Türkçe kalacak; "
                     "exercise_id görünen metin DEĞİLDİR, opak kimliktir ve "
                     "ASLA çevrilmez. "
                     # LP20-TR-04: odak/not, few-shot ve sakatlık blokundaki
                     # İngilizce/klinik terimlerin birebir çevirisi oluyordu
                     # ("Torasik mobilite", "RPE 7, kontrollü tempo").
                     "Üslup: odak ve notu salondaki sıradan bir üyeye konuşan "
                     "deneyimli bir antrenör gibi sade, günlük Türkçeyle yaz; "
                     "odak kısa bir başlık kalsın, not o harekette ne "
                     "yapacağını söylesin. Anatomik/klinik jargon (torasik, "
                     "skapular, lomber, fleksiyon) ve yukarıdaki İngilizce "
                     "ifadelerin birebir çevirisi yerine üst sırt, kürek "
                     "kemikleri, bel gibi bilinen kelimeler kullan (ör. "
                     "\"torasik mobilite\" yerine, harekete uygunsa \"Üst "
                     "sırtını yavaşça döndür, belini sabit tut\"); squat, "
                     "deadlift, plank gibi yerleşik adları çevirme. RPE değerini "
                     "değiştirme; açıklaman gerekirse günün yalnızca ilk "
                     "notunda kısaca açıkla (kalan tekrar ≈ 10 - RPE; ör. RPE 7 "
                     "= setin sonunda yaklaşık 3 tekrar daha). Not iki kısa "
                     "cümleyi geçmesin ama gerekli teknik ve güvenlik/sakatlık "
                     "ipucunu atlama; harekette olmayan talimat uydurma.")
    cardio_labels = {
        "kosu": "koşu",
        "bisiklet": "bisiklet",
        "yuzme": "yüzme",
        "ip_atlama": "ip atlama",
        "yuruyus": "tempolu yürüyüş",
        "karisik": "karışık",
        "yok": "kardiyo yok",
    }
    cardio_label = cardio_labels.get(preferences.kardiyo_tipi, preferences.kardiyo_tipi)
    style_key = canonical_style(preferences.antrenman_tarzi)
    focus_directive = load_focus_directive(preferences.odak_hedef)
    # With sessions a cardio count is not a day count (6 + 2 fits seven days).
    cardio_unit = "seans" if sessions else "gün"
    if preferences.kardiyo_tipi != "yok":
        cardio_block = (
            f"- Kardiyo türü: {cardio_label}\n"
            f"- Haftada {preferences.kardiyo_gun} {cardio_unit} kardiyo\n"
            f"- Cardio: {cardio_label}, {preferences.kardiyo_gun} {cardio_unit}, "
            f"{preferences.kardiyo_sure} dk, {preferences.kardiyo_yogunluk}"
        )
    else:
        cardio_block = "- Cardio: none (no dedicated cardio-day allocation)"
    choice_lines = "\n".join(
        f"- {choice.exercise_id} | {choice.canonical_name}"
        for choice in exercise_choices.choices
    )
    exercise_choices_block = (
        "\nEXERCISE CHOICES (kapalı liste — exercise_id | katalog adı)\n"
        "Her egzersiz için \"exercise_id\" alanına SADECE aşağıdaki listeden "
        "bir kimliği BİREBİR kopyala.\n"
        "- exercise_id opak bir kimliktir: çevirme, yeniden yazma, kısaltma, "
        "harf değiştirme; listede olmayan kimlik uydurma.\n"
        "- İçerik dili kuralı exercise_id değerlerine UYGULANMAZ.\n"
        "- Katalog adı yalnızca seçim içindir; çıktıya \"isim\" yazma — "
        "egzersiz adını sunucu katalogdan yazar.\n"
        "- Sunucu her exercise_id değerini bu listeye karşı doğrular; listede "
        "olmayan bir kimlik planı geçersiz kılar.\n"
        f"{choice_lines}\n"
    )
    example_id = _example_exercise_id(exercise_choices)
    # The example "not" is what the model imitates on EVERY exercise, so the
    # TR one stays short (output tokens) and exercise-agnostic (the example ID
    # is whichever catalog choice the request allows); same RPE 7 intensity.
    # #547 F-FQA-07: the EN example was the legacy TURKISH note, so English
    # plans imitated a Turkish directive; it is now plain English, same shape.
    if language == "en":
        example_note = "RPE 7, move with control, don't rush"
    else:
        example_note = "RPE 7, hareketi acele etmeden kontrollü yap"
    base = f"""
PROGRAM GENERATION CONTRACT
- LLM sınıflandırma yapmayacak; sınıflandırma deterministik olarak önceden yapıldı.
- Final classified level: {classification.level}
- Confidence: {classification.confidence}
- Constraints applied: {', '.join(classification.constraints_applied) or 'none'}
- Risk flags: {', '.join(classification.risk_flags) or 'none'}
- Recovery capacity factor: {context.recovery_capacity_factor}
- Volume guideline: {context.volume_guideline}
- Intensity guideline: {context.intensity_guideline}
- Progression: {context.progression_guideline}
- Deload: {context.deload_guideline}
- Style directive: {context.style_directive}
- Canonical program style: {style_key} ({preferences.antrenman_tarzi})

USER PROFILE
- Profile goal (body/composition context): {coach_privacy.token(features.goal, coach_privacy.GOALS)}
- Program focus (odak_hedef={preferences.odak_hedef}): {focus_directive}
- Self-reported level: {coach_privacy.token(features.self_reported_level, coach_privacy.LEVELS)}
- Current activity: {coach_privacy.token(features.current_activity, ("sedentary", "active", "very_active"))}
- Age: {features.age or 'unknown'}
- Weight: {features.weight or 'unknown'} kg
- Weekly frequency tolerance: {preferences.gun_sayisi}
- Equipment: {preferences.ekipman}
- Focus: {preferences.odak}
- Session duration: {preferences.sure} dk
{cardio_block}

MOVEMENT COVERAGE REQUIRED
{', '.join(context.movement_coverage)}
{exercise_choices_block}
STYLE FEW-SHOT REFERENCE
{few_shot[:2500]}

{injury_text}

PROGRAM RULES
1. {allocation_rule}
2. "gun" alanı sadece şu değerlerden biri olsun: Pazartesi, Salı, Çarşamba, Perşembe, Cuma, Cumartesi, Pazar.
3. "tip" alanı sadece antrenman, dinlenme veya kardiyo olsun.
4. Aynı ağır pattern iki gün üst üste gelmesin; recovery factor düşükse hacim ve RPE azalt.
5. Her antrenman gününde gerçekçi egzersiz, set, tekrar, dinlenme ve kısa teknik not yaz.
6. {lang_rule}
7. SADECE tek bir JSON nesnesi döndür. Markdown/kod çiti/yorum yok.
8. Yalnızca şemadaki anahtarları kullan; ekstra anahtar ekleme.
9. Egzersiz nesnesi tam olarak exercise_id, set, tekrar, dinlenme, not içersin; exercise_id EXERCISE CHOICES listesinden birebir kopyalanır, "isim" alanı yazılmaz.
10. set bir tamsayı olsun; sure_dk ve tahmini_kalori tamsayı olsun.
11. {cardio_rule}
12. tip="dinlenme" günü HİÇBİR egzersiz içermez: "egzersizler": [] olmalı. Aktif toparlanma önerisini o günün "odak" alanına yaz; yürüyüş/esneme/mobilite dahil hiçbir hareketi dinlenme gününün egzersiz listesine ekleme.

JSON FORMAT
{{"program":[{{"gun":"Pazartesi","tip":"antrenman","odak":"Full Body","sure_dk":45,"tahmini_kalori":320,"egzersizler":[{{"exercise_id":"{example_id}","set":3,"tekrar":"8-12","dinlenme":"90 sn","not":"{example_note}"}}]}}],"haftalik_ozet":{{"toplam_antrenman_gun":{preferences.gun_sayisi},"toplam_tahmini_kalori":1400,"yogunluk_skoru":7,"denge_skoru":8,"uygunluk_skoru":8}}}}
{cardio_example}
""".strip()
    # V12-10: a fixed split adds its role directive; otomatik is byte-identical.
    from app.services.training_generation.split_generation import prompt_block
    split_text = prompt_block(exercise_choices, preferences)
    if not split_text:
        return base
    return f"{base}\n\n{split_text.strip()}"
