"""Coach saved-plan request intent (V12-04 fallback, PR #603 P2 root cause).

The server fallback in ``capability_request`` may replace the model's reply
with a permission offer. That is only acceptable when the user CLEARLY told
Coach to act on their own saved plan. The first two attempts asked "does the
message contain plan vocabulary and no veto word?", so every unvetoed phrase
with an edit verb and a plan-ish word misfired ("Delete my last workout",
"Move on to the next exercise", "Show a sample meal plan").

This module asks the positive question instead, per clause:

1. **Speech act.** Is the clause a directive addressed to Coach? EN: an
   imperative verb at the clause start, optionally framed ("can/could/would/
   will you", "I want/need/would like you to", "go ahead and", "let us").
   TR: an imperative, "-ir misin", "-meni istiyorum" form of an edit/read stem.
   A bare "?" on anything else is a question, not a request.
2. **Object.** What does the verb act on? EN: the noun phrase right after the
   verb; its HEAD decides. The saved plan is a plan noun the user owns ("my
   plan", "planımı") or one scoped by a weekday ("Monday's workout"), with no
   modifier outside the plan vocabulary ("my subscription plan", "Monday's
   dentist visit") and no log/history modifier ("my last workout", "workout
   history"). A plan unit (catalog exercise, set, rep, training day) counts
   when it names a catalog exercise or is moved to/from the saved plan, a
   weekday or a catalog exercise.
3. **Polarity and modality.** A clause that negates, declines or defers the
   action, or wraps it in a condition, hypothetical, advice or ability
   question, is not a request.

Every clause gets one :data:`KINDS` category. The message is a request only
when its clauses request exactly one capability and no other clause carries
something Coach must answer itself (a question, pain report, decline, sample
plan, exercise guidance or progress question). Everything else keeps the
model's reply. A miss only means the pre-V12 behaviour; a false offer is the
defect. Pure and deterministic: no AI call, no I/O beyond the static exercise
catalog lookup.
"""
import re
import unicodedata
from dataclasses import dataclass

from app.services import coach_capabilities

# --- categories --------------------------------------------------------------

EDIT_TRAINING_PLAN = "edit_training_plan"
ACCESS_NUTRITION_PLAN = "access_nutrition_plan"
GENERAL_QUESTION = "general_question"
SAMPLE_PLAN = "sample_plan"
EXERCISE_GUIDANCE = "exercise_guidance"
PAIN_REPORT = "pain_report"
DECLINED = "declined"
PROGRESS_QUESTION = "progress_question"
AMBIGUOUS = "ambiguous"
LOGGED_ACTIVITY = "logged_activity"
OTHER = "other"

KINDS = (EDIT_TRAINING_PLAN, ACCESS_NUTRITION_PLAN, GENERAL_QUESTION, SAMPLE_PLAN,
         EXERCISE_GUIDANCE, PAIN_REPORT, DECLINED, PROGRESS_QUESTION, AMBIGUOUS,
         LOGGED_ACTIVITY, OTHER)

_CAPABILITY = {
    EDIT_TRAINING_PLAN: coach_capabilities.TRAINING_PLAN_WRITE,
    ACCESS_NUTRITION_PLAN: coach_capabilities.NUTRITION_PLAN_ACCESS,
}
#: A clause of one of these kinds needs Coach's own answer: the message keeps
#: the model's reply even when another clause is a request.
_BLOCKING = frozenset({GENERAL_QUESTION, SAMPLE_PLAN, EXERCISE_GUIDANCE, PAIN_REPORT,
                       DECLINED, PROGRESS_QUESTION, AMBIGUOUS, LOGGED_ACTIVITY})


@dataclass(frozen=True)
class Intent:
    kind: str
    capability: str | None = None


# --- normalisation -----------------------------------------------------------

_APOSTROPHES = re.compile(r"[’‘ʼ´`]")
_CONTRACTIONS = (
    (r"\bcan'?t\b|\bcannot\b", "can not"),
    (r"\bwon'?t\b", "will not"),
    (r"\bshan'?t\b", "shall not"),
    (r"\b(do|does|did|is|are|was|were|would|should|could|must|need|has|have|had)n'?t\b",
     r"\1 not"),
    (r"\bi'd\b", "i would"),
    (r"\b(you|we|they|he|she)'d\b", r"\1 would"),
    (r"\blet's\b", "let us"),
    (r"\bi'?m\b", "i am"),
    (r"\b(you|we|they)'re\b", r"\1 are"),
    (r"\b(i|you|we|they)'ve\b", r"\1 have"),
    (r"\b(i|you|we|they|it|that)'ll\b", r"\1 will"),
    (r"\b(it|that|what|there|here|who|where|how|this)'s\b", r"\1 is"),
    (r"\bwanna\b", "want to"),
    (r"\bgonna\b", "going to"),
    (r"\b(?:pls|plz)\b", "please"),
)
_CONTRACTIONS = tuple((re.compile(p), r) for p, r in _CONTRACTIONS)


#: Marker normalize() puts after a non-user "<name>'s" owner.
FOREIGN_OWNER = "xowner"
_TIME_OWNERS = frozenset(
    "monday tuesday wednesday thursday friday saturday sunday today tonight tomorrow yesterday"
    " week weeks month months year day days morning afternoon evening night weekend".split())


def _fold(text):
    stripped = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(c for c in stripped if not unicodedata.combining(c)).casefold().replace("ı", "i")


def normalize(message):
    """Folded, contraction-expanded text (EN possessive and TR suffix apostrophes dropped)."""
    text = _APOSTROPHES.sub("'", _fold(message))
    for pattern, replacement in _CONTRACTIONS:
        text = pattern.sub(replacement, text)
    # "mike's routine" -> "mike xowner routine": somebody else's, never the user's
    # (#603 delta review A). Weekday/time words keep no owner ("monday's" -> "monday").
    text = re.sub(r"\b(\w+)'s\b",
                  lambda m: m.group(1) if m.group(1) in _TIME_OWNERS else m.group(1) + " " + FOREIGN_OWNER,
                  text)
    # TR "squat'ı" -> "squat" (the case suffix carries no intent).
    text = re.sub(r"(\w)'\w{1,5}\b", r"\1", text)
    text = text.replace("'", " ")
    # "değişiklik yap-" is the analytic form of "değiştir-".
    text = re.sub(r"\bdegisiklik(?:ler)?(?:i)? yap", "degistir", text)
    return re.sub(r"[ \t]+", " ", text)


# --- lexicons ----------------------------------------------------------------

def _words(pattern):
    return re.compile(r"\b(?:" + pattern + r")\b")


_PAIN = re.compile(
    r"\b(?:pain\w*|hurts?|hurting|hurted|sore|soreness|aches?|aching|achy|injur\w*|strain\w*"
    r"|sprain\w*|tweak\w*|discomfort|cramp\w*|twinge\w*|numb(?:ness|ed)?|swollen|swelling|tendinitis"
    r"|tendonitis|pulled (?:a )?muscle)\b"
    r"|\b(?:agri\w*|aci(?:yor|di|r|si|sini|m|mi)?\w*|sakat\w*|incin\w*|sizla\w*|burkul\w*"
    r"|kramp\w*|uyus\w*|zorlan\w*)\b")
_DECLINE = re.compile(
    r"\b(?:never ?mind|forget (?:it|that|about it)|no thanks?|no thank you|scratch that"
    r"|ignore that|cancel that|not now|not today|not yet|not right now|maybe later|later"
    r"|some other time|another time|eventually|someday|at some point|hold off|leave it"
    r"|leave (?:my|the) \w+ (?:alone|as it is|as is)|keep (?:my|the) \w+ (?:as it is|as is)"
    r"|undo|cancel|revert|or not|maybe not|just kidding|kidding|joking|jk|lol)\b"
    # Deferred to a later time or event (#603 delta review P3).
    r"|\bafter (?:my|the|our|this|that) (?:\w+ )?(?:exams?|tests?|finals|competition|contest"
    r"|race|meet|tournament|match|game|season|holidays?|vacation|trip|wedding|surgery|break"
    r"|semester|deadline|event|show|marathon)\b"
    r"|\bin (?:a|an|one|two|three|four|five|six|a few|few|several|\d+) (?:more )?"
    r"(?:days?|weeks?|months?|years?)\b"
    r"|\b(?<!for )(?<!for the )next (?:month|year)\b"
    r"|\b(?:tomorrow|after (?:i|we|you)\b)"
    r"|\b(?:yarin\w*|\w+ sonunda|haftaya|seneye|gelecek (?:hafta|ay|yil)\w*|ay(?:a)? sonra|hafta sonra|yil sonra"
    r"|sinav\w* sonra\w*|yarisma\w* sonra\w*)\b"
    r"|^(?:sonra|sonra bakariz|sonra yap\w*)$"
    r"|\b(?:vazgec\w*|bosver\w*|bos ver\w*|gerek yok|sonra bak\w*|daha sonra|simdilik"
    r"|ileride|beklesin|kalsin|dursun|iptal\w*|geri al\w*|saka\w*|takil\w*)\b")
_NEGATION = re.compile(
    r"\b(?:not|no|never|nothing|none|nobody|neither|nor|without|no longer|stop)\b"
    r"|\b(?:degil|yok|hic|asla|istemiyorum|istemem|istemiyoruz|dokunma\w*|elleme\w*)\b"
    r"|\b\w+m[ea]d[iu]\w*|\b\w+m[iu]yor\w*|\b\w+m[ea]z(?:s[ae]\w*)?\b"
    r"|\b(?:ekle|cikar|sil|kaldir|degistir|guncelle|tasi|artir|arttir|azalt|dusur|duzenle|koy"
    r"|kisalt|uzat)y?m[ea](?:y[iu]n(?:[iu]z)?|s[iu]n(?:l[ae]r)?)?\b")
_CONDITIONAL = re.compile(
    r"\b(?:if|unless|whether|suppose|supposing|imagine|hypothetical\w*|in theory|in case"
    r"|what if|might|maybe|perhaps|possibly|thinking (?:about|of)|considering|wonder\w*"
    r"|curious|should|shall i|ought|do you think|would (?:it|that|this)|is it (?:ok|okay"
    r"|good|better|worth|bad|wise|smart|fine|safe)|good idea|bad idea|worth it|recommend\w*"
    r"|suggest\w*|advice|advise|can i|could i|may i|am i able|is it possible)\b"
    r"|\b(?:eger|sayet|madem|farz\w*|diyelim|varsay\w*|olsa\w*|teorik\w*|merak\w*|belki"
    r"|acaba|sence|mantikli|iyi olur|iyi mi|oner\w*|tavsiye\w*"
    r"|dedim|demistim|demedim|yazdim|yazmistim|diye|diyorum|dersem|dedi\w*)\b"
    r"|\b(?:i (?:said|wrote|told|asked)|he said|she said|they said|someone said)\b"
    r"|\b\w+(?:meli|mali)\w*"
    r"|\b\w{2,}(?:s[ae]m|s[ae]k|s[ae]n[iu]z|s[ae]ydi\w*)\b"
    r"|\b\w+(?:[ea]y[iu]m|[ea]l[iu]m|sem|sam|sek|sak|s[iu]n)\s+m[iu]\b")
_WH = re.compile(
    r"\b(?:how|why|what|which|when|where|who|whose|whom)\b"
    r"|\b(?:nasil|neden|niye|nicin|ne zaman|hangi\w*|kac\w*|ne|neler\w*|kim\w*|nerede\w*)\b")
_INFO = re.compile(
    r"^(?:(?:can|could|would|will) you )?(?:please )?(?:tell|explain|describe|teach|remind"
    r"|walk me through|talk me through|help me understand|let me know)\b"
    r"|\b(?:acikla\w*|anlat\w*|ogret\w*|soyle\w*|bilgi ver\w*)\b")
_PROGRESS = re.compile(
    r"\b(?:progress\w*|improv\w*|results?|gains?|stats|statistics|streak|personal (?:best|record)"
    r"|update me|update us|how am i doing|how is it going|am i on track)\b"
    r"|\b(?:ilerleme\w*|gelisim\w*|sonuc\w*|istatistik\w*|nasil gidiyor\w*)\b")
_GUIDANCE = re.compile(
    r"\b(?:move on|go on|next (?:exercise|set|rep|movement)|previous (?:exercise|set)"
    r"|this (?:set|exercise|rep)|current (?:set|exercise)|skip (?:this|to|the next|ahead)"
    r"|go back|start (?:my |the )?(?:workout|session|timer)|finish (?:my |the )?(?:workout|session)"
    r"|end (?:my |the )?(?:workout|session)|pause|resume|timer|stopwatch|countdown|music"
    r"|playlist|song|video|demonstrat\w*|form|technique|cue|cues|how to do|right now"
    r"|how (?:do|should|can) (?:i|you|we) (?:do|perform|execute))\b"
    r"|\b(?:siradaki|sonraki (?:sete|egzersize|harekete)|gec\w*|atla\w*|baslat\w*|bitir\w*"
    r"|duraklat\w*|zamanlayici\w*|sayac\w*|kronometre\w*|muzik\w*|sarki\w*|video\w*"
    r"|teknik\w*|form\w*)\b")
_SAMPLE = re.compile(
    r"\b(?:sample|example|template|typical|generic|standard|someone else|bodybuilder\w*"
    r"|athlete\w*|beginner\w*|celebrit\w*|other people)\b"
    r"|\b(?:a|an|any|some) (?:\w+ ){0,3}(?:plan|program|programme|routine|split)\b"
    r"|\b(?:create|make|build|design|write|generate|draft|give me|suggest|recommend) (?:me )?"
    r"(?:a|an|some|new|another)\b"
    r"|\b(?:ornek\w*|bir (?:\w+ ){0,2}(?:plan|program|rutin)\w*|yeni (?:bir )?(?:plan|program)\w*"
    r"|hazirla\w*|olustur\w*)\b")
_LOG = re.compile(
    r"\b(?:last|previous|past|completed|finished|logged|recorded|earlier|yesterday|recent"
    r"|history|log|logs|logged|logging|entry|entries|diary|journal|tracker|records?|ago)\b"
    r"|\b(?:gunlug\w*|gunluk\w*|kayit\w*|kayd\w*|gecmis\w*|son|dunku\w*|tamamla\w*"
    r"|bitirdig\w*|yaptig\w*)\b")
_OTHER_DOMAIN = re.compile(
    r"\b(?:subscription|payment|billing|premium|membership|account|profile|password|email"
    r"|notifications?|reminders?|language|settings?|username|phone|meeting|appointment"
    r"|calendar|travel|trip|data plan|vacation|dentist|doctor|work|business)\b"
    r"|\b(?:abonelik\w*|odeme\w*|uyelik\w*|hesab\w*|hesap\w*|profil\w*|sifre\w*|bildirim\w*"
    r"|hatirlat\w*|ayar\w*|toplanti\w*|randevu\w*|takvim\w*|seyahat\w*|tatil\w*|is plan\w*)\b")
#: Price or subscription wording: the "plan" is a product, not a training plan (#603 round 3 B).
_COMMERCE = re.compile(
    r"\b(?:expensive|cheap\w*|price\w*|pricing|cost\w*|pay|paying|paid|payment|bill\w*|charge\w*"
    r"|refund\w*|yearly|annual\w*|monthly|weekly plan price|tier|upgrade|downgrade|trial"
    r"|discount\w*|family plan|pro plan|plus plan|free plan|apple|google|tv|screen|app|widget"
    r"|mode|theme)\b"
    r"|\b(?:pahali\w*|ucuz\w*|fiyat\w*|ucret\w*|odeme\w*|ode\w*|yillik\w*|aylik\w*"
    r"|indirim\w*|abonelik\w*|paket\w*)\b")
#: A same-day time: "from this morning", "with today's run" (#603 delta review C).
_SAME_DAY = re.compile(r"\b(?:today|tonight|this (?:morning|afternoon|evening)|earlier today"
                       r"|bu (?:sabah|aksam|ogle)\w*|bugun\w*"
                       r"|(?:saat|dakika|gun) once\w*)\b")
_FOOD = re.compile(
    r"\b(?:food|foods|meal|meals|breakfast|lunch|dinner|snack|snacks|calorie|calories|kcal"
    r"|macro|macros|protein|carbs?|fat intake|recipe|nutrition|diet|eating|oats|eggs?"
    r"|chicken|rice|coffee|sugar|shake|supplement\w*)\b"
    r"|\b(?:yemek\w*|ogun\w*|kahvalti\w*|kalori\w*|atistirma\w*|tarif\w*|beslenme\w*"
    r"|diyet\w*|protein\w*|tavuk\w*|pilav\w*|kahve\w*|seker\w*)\b")

# --- directive parsing (EN) --------------------------------------------------

_EN_EDIT = frozenset(
    "add remove delete drop replace swap switch change update modify edit move increase decrease"
    " reduce lower raise rearrange rebuild redo adjust shorten lengthen cut put insert"
    " substitute reschedule shift trade".split())
_EN_READ = frozenset("show open display view see pull bring check review send give read".split())
_EN_LEAD = (r"(?:(?:and|also|now|then|ok|okay|so|hey|hi|hello|coach|just|please|kindly|yes"
            r"|yeah|right|alright)\s+)*")
_EN_FRAME = (r"(?:(?:can|could|would|will)\s+you\s+|i\s+(?:want|need|would\s+like)\s+you\s+to\s+"
             r"|go\s+ahead\s+and\s+|let\s+us\s+|i\s+am\s+asking\s+you\s+to\s+)?")
_EN_POLITE = r"(?:(?:please|just|kindly)\s+)*"
_EN_DIRECTIVE = re.compile(
    r"^" + _EN_LEAD + r"(?P<frame>" + _EN_FRAME + r")" + _EN_POLITE + r"(?P<verb>[a-z]+)\b(?P<rest>.*)$")
#: "add up", "move on", "drop by": not an edit of anything.
_PARTICLES = frozenset("up on by around along off about".split())
_PRONOUNS = frozenset("me us you him her them it everything anything something".split())
_DETERMINERS = frozenset(
    "my our the a an this that these those some any more all every each one two three four five"
    " six seven eight nine ten few couple extra another".split())
_BOUNDARY = frozenset(
    "to from with for on in into onto at by of about after before so that instead please because"
    " since as or than until during if when while then but which and".split())
#: Somebody else's: "her plan", "your program", "mike's routine" (#603 delta review A).
_FOREIGN_OWNERS = frozenset(("his", "her", "hers", "their", "theirs", "your", "yours", "its",
                             FOREIGN_OWNER))
_WEEKDAYS = frozenset("monday tuesday wednesday thursday friday saturday sunday".split())
_PLAN_HEADS = frozenset("plan plans program programs programme programmes routine routines split"
                        " schedule training workout workouts session sessions".split())
_DAY_TYPES = frozenset("leg legs push pull upper lower rest arm arms chest back shoulder"
                       " shoulders core cardio full body glute glutes".split())
_UNIT_HEADS = frozenset("set sets rep reps exercise exercises movement movements lift lifts"
                        " day days superset supersets".split())
_TRAINING_MODIFIERS = frozenset(
    "workout training exercise gym strength lifting weekly current saved whole entire weekday"
    " weekend morning evening home".split()) | _DAY_TYPES | _WEEKDAYS
_NUTRITION_MODIFIERS = frozenset("nutrition nutritional meal meals diet eating food weekly current"
                                 " saved daily whole entire".split())
_NUTRITION_MARK = frozenset("nutrition nutritional meal meals diet eating food".split())
_COMPARATIVES = re.compile(r"\b(?:shorter|longer|easier|harder|lighter|heavier|simpler"
                           r"|more intense|less intense)\b")
_EXECUTION_SCOPE = re.compile(r"\b(?:this|next|current) (?:set|rep|exercise)\b|\bright now\b")


@dataclass(frozen=True)
class _Phrase:
    words: tuple
    possessive: bool
    foreign: bool = False

    @property
    def content(self):
        return tuple(w for w in self.words if w not in _DETERMINERS)

    @property
    def head(self):
        content = self.content
        return content[-1] if content else ""


def _phrase(tokens):
    """The noun phrase at the start of ``tokens`` and the tokens after it."""
    words, index = [], 0
    while index < len(tokens):
        token = tokens[index]
        if token == "and" and words and words[-1] in _WEEKDAYS:
            words.append(token)
            index += 1
            continue
        if token in _BOUNDARY:
            break
        words.append(token)
        index += 1
    possessive = any(w in ("my", "our", "mine") for w in words)
    foreign = any(w in _FOREIGN_OWNERS for w in words)
    return _Phrase(tuple(w for w in words if w != "and"), possessive, foreign), tokens[index:]


def _named_exercise(text):
    """An EXACT catalog exercise named in ``text`` (a plural retried singular).

    A fuzzy ``suggest`` match never counts: the catalog suggests an exercise
    for almost any word ("chicken" -> Chin-Up, "timer" -> Mountain Climber).
    """
    if not text or not text.strip():
        return False
    try:
        from .exercise_grounding import KIND_RESOLVED, resolve_destination
        from .grounding import _exercise_from_text
        name = _exercise_from_text(text)
        if not name:
            return False
        singular = re.sub(r"(?<=\w{3})(?:es|s)$", "", name)
        return any(resolve_destination(candidate).kind == KIND_RESOLVED
                   for candidate in dict.fromkeys((name, singular)))
    except Exception:
        return False


def _plan_object(phrase, modifiers):
    """``phrase`` is the user's saved plan (of the domain ``modifiers`` allows)."""
    content = phrase.content
    if not content or phrase.head not in _PLAN_HEADS and not (
            phrase.head in ("day", "days") and len(content) > 1):
        return False
    if any(w not in modifiers and w not in _PLAN_HEADS and w not in ("day", "days")
           for w in content[:-1]):
        return False
    return phrase.possessive or any(w in _WEEKDAYS for w in content)


def _training_plan(phrase):
    return (not any(w in _NUTRITION_MARK for w in phrase.content)
            and _plan_object(phrase, _TRAINING_MODIFIERS))


def _nutrition_plan(phrase):
    return (phrase.possessive and phrase.head in _PLAN_HEADS
            and any(w in _NUTRITION_MARK for w in phrase.content)
            and _plan_object(phrase, _NUTRITION_MODIFIERS))


def _training_unit(phrase):
    content = phrase.content
    if not content or any(w in _PRONOUNS for w in content):
        return False
    return phrase.head in _UNIT_HEADS or _named_exercise(" ".join(phrase.words))


def _destinations(tokens):
    """``(preposition, noun phrase)`` for each to/from/in/on/into/onto/for/with phrase."""
    found = []
    for index, token in enumerate(tokens):
        if token in ("to", "from", "in", "on", "into", "onto", "for", "with"):
            phrase, _rest = _phrase(tokens[index + 1:])
            if phrase.words:
                found.append((token, phrase))
    return found


_PLAN_TIMES = frozenset("next this coming week weeks weekend".split())


def _plan_unit_target(phrase, preposition="to"):
    """Where a saved plan itself can go: a weekday, a day/set/rep count, a day type,
    an exercise, a training plan shape (#603 delta review B: never "the family plan",
    "Apple Health", "dark mode", "yearly")."""
    content = phrase.content
    if not content or phrase.foreign:
        return False
    if preposition == "for" and all(w in _PLAN_TIMES for w in content):
        return True                      # "for next week"
    # A count needs its unit ("4 days", never "2 hours ago"); a lone "back"/"top"
    # is a position, not a back day.
    if any(w in _WEEKDAYS or w in _UNIT_HEADS for w in content):
        return True
    if any(w in _DAY_TYPES for w in content) and content not in (("back",), ("top",)):
        return True
    if phrase.head in _PLAN_HEADS and all(w in _TRAINING_MODIFIERS or w in _PLAN_HEADS
                                          for w in content):
        return True
    return _named_exercise(" ".join(phrase.words))


def _en_request(clause):
    """``EDIT_TRAINING_PLAN`` / ``ACCESS_NUTRITION_PLAN`` / ``LOGGED_ACTIVITY`` / ``OTHER``."""
    match = _EN_DIRECTIVE.match(clause)
    if match is None:
        return None
    verb, rest = match.group("verb"), match.group("rest").split()
    if verb not in _EN_EDIT and verb not in _EN_READ and verb != "make":
        return None
    if rest and rest[0] in _PARTICLES:
        return OTHER
    if rest and rest[0] == "out" and verb in ("swap", "switch", "trade", "change"):
        rest = rest[1:]
    if verb in _EN_READ and rest and rest[0] == "me":
        rest = rest[1:]
    if verb == "make":
        if not rest or not _COMPARATIVES.search(" ".join(rest)):
            return OTHER
        rest = _COMPARATIVES.split(" ".join(rest))[0].split()
    phrase, after = _phrase(rest)
    if not phrase.content or phrase.head in _PRONOUNS or any(w in _PRONOUNS for w in phrase.content):
        return OTHER
    if _LOG.search(" ".join(phrase.words)):
        return LOGGED_ACTIVITY
    targets = _destinations(after)
    destinations = [d for _prep, d in targets]
    if phrase.foreign or any(d.foreign for d in destinations):
        return OTHER                     # somebody else's plan or routine
    # A plan-noun destination must be the user's own saved plan ("the team plan",
    # "mikes plan" are not; #603 round 3 A).
    if any(d.head in _PLAN_HEADS and not _training_plan(d) and not _nutrition_plan(d)
           for d in destinations):
        return OTHER
    if verb in _EN_READ:
        return ACCESS_NUTRITION_PLAN if _nutrition_plan(phrase) else OTHER
    if _nutrition_plan(phrase) or any(_nutrition_plan(d) for d in destinations):
        return ACCESS_NUTRITION_PLAN
    if _FOOD.search(clause) or _OTHER_DOMAIN.search(clause):
        return OTHER
    if any(_LOG.search(" ".join(d.words)) for d in destinations) or any(
            prep in ("from", "with") and _SAME_DAY.search(" ".join(d.words)) for prep, d in targets):
        return LOGGED_ACTIVITY
    # "Add squats to my shopping list": a possessive destination outside the plan.
    if any(d.possessive and not _training_plan(d) for d in destinations):
        return OTHER
    if _training_plan(phrase):
        # The plan itself moves only to a plan unit, never to a product or app
        # target, whatever the preposition (#603 round 3 B).
        if any(not _plan_unit_target(d, prep) for prep, d in targets):
            return OTHER
        return EDIT_TRAINING_PLAN
    if _training_unit(phrase) and (
            _named_exercise(" ".join(phrase.words))
            or any(_training_plan(d) or _named_exercise(" ".join(d.words))
                   or any(w in _WEEKDAYS for w in d.content) for d in destinations)):
        return EDIT_TRAINING_PLAN
    return OTHER


# --- directive parsing (TR) --------------------------------------------------

_TR_EDIT_STEMS = (r"ekle|cikar|sil|kaldir|degistir|guncelle|tasi|artir|arttir|azalt|dusur"
                  r"|duzenle|koy|kisalt|uzat|hafiflet|agirlastir|kolaylastir|zorlastir")
_TR_READ_STEMS = r"goster|ac|getir"


def _tr_token(stems):
    return re.compile(
        r"(?:" + stems + r")(?:y?[iu]n(?:[iu]z)?|sene|sana|senize|saniza|y?[ea]l[iu]m)?")


def _tr_ask(stems):
    return re.compile(
        # -(y)AbIlIr misin, -Ir/-Ar misin; never -mIş/-dI/-AcAk (#603 delta review D).
        r"\b(?:" + stems + r")(?:y?[ea]bil[iu]r|[iuea]?r)\s+m[iu]s[iu]n(?:[iu]z)?\b"
        r"|\b(?:" + stems + r")y?m[ea](?:n[iu]|n[iu]z[iu]|s[iu]n[iu])\s+"
        r"(?:istiyorum|isterim|istiyoruz|isteriz|rica)\w*")


_TR_EDIT_TOKEN, _TR_EDIT_ASK = _tr_token(_TR_EDIT_STEMS), _tr_ask(_TR_EDIT_STEMS)
_TR_READ_TOKEN, _TR_READ_ASK = _tr_token(_TR_READ_STEMS), _tr_ask(_TR_READ_STEMS)
#: First-person possessive plan noun: planım, programımı, antrenmanımdaki ...
_TR_OWN_PLAN = re.compile(
    r"\b(?:plan|program|rutin|antrenman|idman)[iu]m(?:[iu]z)?"
    r"(?:[iu]|[ea]|d[ae]|d[ae]n|d[ae]ki|[iu]n|l[ae])?\b")
_TR_NUTRITION = re.compile(r"\b(?:beslenme|diyet|ogun|yemek) (?:plan|program)[iu]m\w*\b"
                           r"|\bdiyet(?:plan)?[iu]m\w*\b")
_TR_WEEKDAY = re.compile(r"\b(?:pazartesi|sali|carsamba|persembe|cuma|cumartesi|pazar)\w*\b")
_TR_UNIT = re.compile(r"\b(?:set\w*|egzersiz\w*|hareket\w*|tekrar\w*|gun\w*)\b")
_TR_SUFFIX = re.compile(r"(?<=\w{3})(?:y?[iuea]|n?d[ae]n|n?d[ae]|n[iu]n)\b")


def _tr_directive(clause, token, ask):
    if ask.search(clause):
        return True
    return any(token.fullmatch(word) for word in re.findall(r"\w+", clause))


def _tr_request(clause):
    edit = _tr_directive(clause, _TR_EDIT_TOKEN, _TR_EDIT_ASK)
    read = _tr_directive(clause, _TR_READ_TOKEN, _TR_READ_ASK)
    if not (edit or read):
        return None
    if _LOG.search(clause) or _SAME_DAY.search(clause):
        return LOGGED_ACTIVITY
    if _TR_NUTRITION.search(clause):
        return ACCESS_NUTRITION_PLAN
    if not edit or _FOOD.search(clause) or _OTHER_DOMAIN.search(clause):
        return OTHER
    if _TR_OWN_PLAN.search(clause):
        return EDIT_TRAINING_PLAN
    return EDIT_TRAINING_PLAN if _tr_names_exercise(clause) else OTHER


#: Tokens that never belong to an exercise name in a TR edit clause.
_TR_FILLER = re.compile(
    r"(?:" + _TR_EDIT_STEMS + r"|" + _TR_READ_STEMS + r")\w*|m[iu]s[iu]n\w*|isti\w*|rica\w*"
    r"|yerine|bir|ve|ile|lutfen|hocam|koc|gun\w*|\d+"
    r"|(?:pazartesi|sali|carsamba|persembe|cuma|cumartesi|pazar)\w*")


def _tr_names_exercise(clause):
    """A catalog exercise named in a TR clause (verb/weekday/case suffix dropped)."""
    if _named_exercise(clause):
        return True
    segments, current = [], []
    for word in clause.split():
        if _TR_FILLER.fullmatch(word):
            segments.append(current)
            current = []
        else:
            current.append(_TR_SUFFIX.sub("", word))
    segments.append(current)
    return any(segment and _named_exercise(" ".join(segment)) for segment in segments)


# --- clauses and the message rule ---------------------------------------------

_SENTENCE = re.compile(r"[^.!?\n]+[.!?]*")
_CLAUSE_SPLIT = re.compile(r"\s*[,;:]\s*|\s+(?:but|and then|then|ama|fakat|ancak|sonra)\s+")
_NEUTRAL = re.compile(
    r"^(?:hi|hey|hello|coach|ok|okay|thanks?|thank you|please|yes|yeah|alright|right|so"
    r"|merhaba|selam|hocam|koc|tamam|tesekkurler|tesekkur ederim|sagol|lutfen|evet)$")
_EN_POLAR = re.compile(r"^(?:is|are|am|do|does|did|was|were|have|has|will|would|should|could"
                       r"|can|may|shall)\b")


def _clauses(text):
    out = []
    for sentence in _SENTENCE.findall(text):
        question = "?" in sentence
        parts = [p.strip(" .!?") for p in _CLAUSE_SPLIT.split(sentence.strip())]
        parts = [p for p in parts if p]
        for index, part in enumerate(parts):
            out.append((part, question and index == len(parts) - 1))
    return out


def _polite_frame(clause):
    match = _EN_DIRECTIVE.match(clause)
    return bool(match and match.group("frame").strip()) or bool(
        _TR_EDIT_ASK.search(clause) or _TR_READ_ASK.search(clause))


def _deferred_after(clause):
    """"after Christmas", "after summer": a later time, unless "after" names a plan
    position (an exercise, weekday or set: "move bench press after squats")."""
    for match in re.finditer(r"\bafter (.+)$", clause):
        phrase, _rest = _phrase(match.group(1).split())
        if not phrase.content:
            continue
        if (any(w in _WEEKDAYS or w in _UNIT_HEADS for w in phrase.content)
                or _named_exercise(" ".join(phrase.words))):
            continue
        return True
    return False


def classify_clause(clause, question=False):
    """The :data:`KINDS` category of one normalised clause."""
    if not clause or _NEUTRAL.match(clause):
        return OTHER
    if _PAIN.search(clause):
        return PAIN_REPORT
    if _DECLINE.search(clause):
        return DECLINED
    request = _en_request(clause) or _tr_request(clause)
    if request in _CAPABILITY and _deferred_after(clause):
        return DECLINED
    if _NEGATION.search(clause) and (request is not None or re.search(
            r"\b(?:plan|program|programme|routine|workout|training)\b"
            r"|\b(?:want|need|like) you to\b", clause) or _TR_OWN_PLAN.search(clause)):
        return DECLINED
    asks = _WH.search(clause) or _INFO.search(clause)
    if _CONDITIONAL.search(clause) and not asks:
        return AMBIGUOUS
    if asks:
        if _PROGRESS.search(clause):
            return PROGRESS_QUESTION
        if _GUIDANCE.search(clause) or (request is None and _named_exercise(clause)):
            return EXERCISE_GUIDANCE
        return GENERAL_QUESTION
    if (question or _EN_POLAR.match(clause)) and not _polite_frame(clause):
        return PROGRESS_QUESTION if _PROGRESS.search(clause) else AMBIGUOUS
    if _PROGRESS.search(clause) and re.search(r"\bupdate (?:me|us)\b", clause):
        return PROGRESS_QUESTION
    if _GUIDANCE.search(clause) or _EXECUTION_SCOPE.search(clause):
        return EXERCISE_GUIDANCE
    if _SAMPLE.search(clause):
        return SAMPLE_PLAN
    return request or OTHER


def classify(message):
    """The message's :class:`Intent`; ``capability`` only for a clear request."""
    if not isinstance(message, str) or not message.strip():
        return Intent(OTHER)
    text = normalize(message)
    clauses = _clauses(text)
    kinds = [classify_clause(clause, question) for clause, question in clauses]
    blocking = [kind for kind in kinds if kind in _BLOCKING]
    requested = {kind for kind in kinds if kind in _CAPABILITY}
    if blocking:
        return Intent(blocking[0])
    if requested and _COMMERCE.search(text):
        return Intent(AMBIGUOUS)         # a product/price "plan" (#603 round 3 B)

    if len(requested) == 1:
        kind = requested.pop()
        return Intent(kind, _CAPABILITY[kind])
    if requested:
        return Intent(AMBIGUOUS)
    return Intent(OTHER)


def explicit_capability(message):
    """The capability an explicit saved-plan request needs, else ``None``."""
    return classify(message).capability
