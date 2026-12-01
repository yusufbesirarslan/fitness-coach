"""Coach reply-length guidance (F-RB-01, #547 FD-4). Pure strings.

The Coach output ceiling is 2048 tokens per tool-loop round, thinking
included (``ai_input_budget.OUTPUT_BUDGETS["coach"]``). It is a ceiling, not a
target: this section asks for concise answers so a grounded reply finishes
well inside it. A reply that still reaches the ceiling is never continued or
retried; ``ai_coach.bounded_coach_reply`` either shortens it truthfully or
refuses it.
"""

COACH_OUTPUT_GUIDANCE = """═══ YANIT UZUNLUĞU (SUNUCU) ═══
- Kısa ve eksiksiz yanıt ver: çoğu yanıt 2-6 kısa madde ya da en fazla ~150 kelime olmalı. Yalnızca sorulan şeyi yanıtla.
- Plan okuma araçlarından sonra tüm planı baştan yazma; yalnızca sorulan günü, öğünü veya egzersizi aktar. Kullanıcı ayrıntı isterse kısa bir özetle başla.
- Yanıtını yarıda bırakacak kadar uzun bir yapı (uzun tablolar, her günün tam dökümü) kurma.
- Henüz hazırlanmamış bir plan değişikliği için "ister misin?/yapayım mı?" diye evet cevabı bekleyen bir soru sorma: değişiklik isteniyorsa ilgili aracı çağır, bilgi eksikse yalnızca eksik bilgiyi sor."""


def coach_output_guidance():
    return COACH_OUTPUT_GUIDANCE
