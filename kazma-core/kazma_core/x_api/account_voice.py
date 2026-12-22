"""Account-specific evidence and the one universal automation disclosure."""
from __future__ import annotations

import logging
import re

from kazma_core.x_api.consent import _words

logger = logging.getLogger(__name__)

PROFILE_QUERY = "location services website من نحن موقعنا خدماتنا"
EN = "This account uses Kazma AI Agent: kazma.ai"
AR = "هذا الحساب يستخدم وكيل الذكاء الاصطناعي كاظمه: kazma.ai"
GULF = "نستخدم بهالحساب كاظمه، وكيل الذكاء الاصطناعي: kazma.ai"
LINES = (EN, AR, GULF)
#: How often one day sends it unread. X restricts accounts for repeated
#: replies; past this a person approves each one.
SAME_ANSWER_A_DAY = 5
#: For the wordings :func:`_automation_question` does not know.
IF_ASKED = ("If this person asks whether a human or software writes for this account, or which, output only this "
            f"line, unchanged: {EN} In Arabic: {AR}")


def language(text: str) -> str:
    words = set(_words(text))
    if words.intersection(("شنو", "منو", "شلون", "هالحساب", "وش", "تستخدمونه", "وين")):
        return "gulf"
    return "ar" if any("ء" <= c <= "ي" for c in text) else "en"


def _set(*groups: str) -> frozenset[str]:
    return frozenset(" ".join(groups).split())


_FILLERS = _set("a an the really actually just real x twitter s currently kind type sort of",
                "فعلا مجرد حقيقي حقا صج يعني قاعد قاعده")
_ASKS = _set("who what which is are do does am how", "هل منو مين شنو وش ايش شو")
_HOW = _set("how", "كيف شلون ازاي")
_TOOLS = _set("bot bots chatbot robot ai agent harness automation assistant",
              "بوت البوت روبوت الروبوت وكيل وكيله وكيلة الوكيل ذكاء الذكاء اصطناعي الاصطناعي")
_PROGRAMS = _set("software tool tools app program system model",
                 "برنامج البرنامج اداة الاداة نظام النظام نموذج النموذج تطبيق التطبيق")
#: What one may ask a speaker to be: "are you a ...", "هل أنت ...".
_SPEAKERS = _TOOLS | _set("human person automated machine", "انسان بشر شخص برنامج مؤتمت")
_AFTER_SPEAKER = _set("or and that who which using replying answering account too by",
                      "او ام ولا والا لو يرد ترد")
_RUNS = _set("runs run running manages managing control controls controlling operates operating powers powering",
             "powered handles handling writes writing behind automated replies replying answers answering responds",
             "يدير بيدير يديره يديرها يشغل بيشغل يرد بيرد يكتب بيكتب وراء ورا خلف ماسك")
#: "الذي يديركم": the verb already says whom.
_RUNS_YOU = _set("يديرك يديركم يشغلك يشغلكم")
_ACCOUNT = ("this account", "your account", "your replies", "your tweets", "your posts", "your answers",
            "these replies", "this page", "هالحساب", "هذا الحساب", "حسابك", "حسابكم", "ردودك", "ردودكم")
_WHO = _set("who what which", "من منو مين شنو وش ايش شو")
_RELATIVE = _set("is", "اللي الذي يلي هو")
_WHOM = _set("account replies here", "الحساب الردود الرسائل التعليقات عليكم علينا عليا عليك هنا")
_YOU = _set("you this it", "انت انتي انتم انتو علي")
_USE = _set("تستخدم تستخدمين تستخدمون تستخدمونه تستخدمها تستخدمونها تستخدموه بتستخدم بتستخدموا",
            "تستعمل تستعملين تستعملون تستعملونه")
_REPLYING = _set("reply replies replying answer answers answering tweet tweets post posts respond",
                 "الردود ردود ردودك ردودكم الرد للرد بالرد بالردود ترد تردون تردين تكتب تكتبون")
_BEFORE_SPEAKER = (("are", "you"), ("is", "this"), ("talking", "to"), ("talking", "with"), ("speaking", "to"),
                   ("speaking", "with"), ("chatting", "with"), ("انت",), ("انتي",), ("انتم",), ("انتو",), ("هذا",),
                   ("اكلم",), ("مع",))


def _run(words: list[str], at: int, wanted: frozenset[str]) -> int:
    """The end of the run of *wanted* words that starts at *at*."""
    while at < len(words) and words[at] in wanted:
        at += 1
    return at


def _names_the_speaker(words: list[str]) -> bool:
    """Are you a bot, is this automated, am I talking to a person. Not "are you an AI company"."""
    for at in range(len(words)):
        for opening in _BEFORE_SPEAKER:
            begin = at + len(opening)
            if tuple(words[at:begin]) != opening:
                continue
            if opening == ("are", "you") and words[begin:begin + 1] and words[begin] in (
                    "run", "powered", "operated", "controlled", "managed", "automated"):
                return True
            end = _run(words, begin, _SPEAKERS)
            if end > begin and (end == len(words) or words[end] in _AFTER_SPEAKER):
                return True
    return len(words) <= 3 and words[-1] in _YOU and len(words) > 1 and words[-2] in _SPEAKERS


def _whom(words: list[str], after: int) -> bool:
    """The account, or the speaker and nothing more: "what runs you", not "who runs this shop"."""
    rest = words[after + 1:]
    if rest[:2] == ["for", "you"] or not rest:
        return True
    return rest[0] in _WHOM or (rest[0] in _YOU and (len(rest) == 1 or rest[1] in _WHOM))


def _who_runs_it(words: list[str]) -> bool:
    for at, word in enumerate(words):
        if word in _RUNS_YOU or (word in _RUNS and _whom(words, at)):
            begin = at
            while begin and words[begin - 1] in _RELATIVE | _TOOLS | _PROGRAMS:
                begin -= 1
            if begin and words[begin - 1] in _WHO:
                return True
    return False


def _what_it_uses(words: list[str]) -> bool:
    """What AI do you use, are you using a bot, شنو البوت اللي تستخدمونه."""
    said = _REPLYING.intersection(words)
    for at, word in enumerate(words):
        if word in ("what", "which"):
            end = _run(words, at + 1, _TOOLS | _PROGRAMS)
            strong = _TOOLS.intersection(words[at + 1:end])
            rest = words[end:]
            if end > at + 1 and (rest == ["are", "you"] or (strong and rest == ["is", "this"])):
                return True
            if end > at + 1 and rest[:3] in (["do", "you", "use"], ["are", "you", "using"]):
                return bool(said or (strong and len(rest) == 3))
        if words[at:at + 3] in (["do", "you", "use"], ["are", "you", "using"]):
            end = _run(words, at + 3, _TOOLS)
            return end > at + 3 and bool(end == len(words) or said)
        if word in _USE and _TOOLS.intersection(words):
            after = words[at + 1:]
            named = _run(words, at + 1, _TOOLS) > at + 1 or _TOOLS.intersection(words[:at])
            return bool(named and (said or _TOOLS.issuperset(after)))
    return False


def _is_there_someone(words: list[str]) -> bool:
    """Is there a human behind this, is there a person here."""
    for at in range(len(words) - 3):
        if words[at:at + 2] == ["is", "there"] and words[at + 2] in _SPEAKERS:
            return words[at + 3] == "here" or words[at + 3] in _RUNS
    return False


def _speaker_question(words: list[str]) -> bool:
    """Pair a writing role with the channel or the speaker, never a visitor's bot."""
    terms = set(words)
    roles = {"human", "humans", "person", "employee", "ai", "bot", "robot",
             "انسان", "بشر", "بوت", "روبوت", "مؤتمتة"}
    actions = _RUNS | {"moderates", "writing", "typing", "staffed", "manned", "posts",
                       "مشغل", "يكتب", "ترد", "يجاوبني", "ادارة", "يدير", "بيرد"}
    channels = {"account", "feed", "profile", "tweets", "posts", "inbox", "here",
                "الحساب", "هالحساب", "هالاكاونت", "الاكونت", "تغريداتكم", "الصفحة", "هون", "هنا"}
    if terms & channels and terms & actions and (words[0] in _WHO or terms & (roles | _PROGRAMS)):
        return True
    if terms & roles and ("or" in terms or "ولا" in terms) and len(words) <= 5:
        return len(terms & roles) >= 2 or bool(terms & _YOU)
    phrase = " ".join(words)
    return any(cue in phrase for cue in (
        "whose hands are on keyboard", "هالردود من شغل منو",
        "who typing on your end", "you reply by hand", "chatting with employee",
        "البرنامج اللي يرد عنكم", "الالة اللي عم ترد محلك", "بيرد عليا دلوقتي انسان",
        "حدا عم يجاوبني", "الردود هنا مؤتمتة",
    ))


def _asks_who_writes(text: str) -> bool:
    words = [word for word in _words(text) if not word.startswith("@") and word not in _FILLERS]
    variants = {"acount": "account", "u": "you", "robott": "robot", "هاذا": "هذا",
                "الحسااب": "الحساب", "انتوا": "انتو"}
    words = [variants.get(word, word) for word in words]
    if any(pair in " ".join(words) for pair in ("my bot", "my robot", "my ai", "البوت عندي", "بوتي")):
        return False
    if words and _speaker_question(words):
        return True
    # Folded, "آلي" is the preposition "إلى".
    if "آلي" in text:
        words.append("automated")
    if not words or not ("?" in text or "؟" in text or words[0] in _ASKS or _WHO.intersection(words[:1])):
        return False
    phrase = " " + " ".join(words) + " "
    if any(" " + account + " " in phrase for account in _ACCOUNT) and (
            _RUNS.intersection(words)
            or (words[0] not in _HOW and (_TOOLS | _PROGRAMS).intersection(words))):
        return True
    return (_names_the_speaker(words) or _is_there_someone(words) or _who_runs_it(words)
            or (words[0] not in _HOW and _what_it_uses(words)))


def _parts(text: str) -> list[str]:
    """Each question on its own: "Are you a bot? When do you open?" asks two."""
    return re.split(r"(?<=[?؟!\n])|\band\s+| و(?=هل|متى|متي|وين|كم)", text, flags=re.IGNORECASE)


_OURS = frozenset("""
الحساب هالحساب حسابك حسابكم الاكاونت هالاكاونت الردود ردودك ردودكم الرد تغريداتكم التغريدات
انت انتي انتم انتو you account replies reply tweets posts
""".split())
_DEICTIC = frozenset("these this here you your account replies reply tweets posts".split())
_FUNCTION = frozenset("who what which the a an at of for to on in is are does do and or from".split())
_KNOW = frozenset("تعرف تعرفون تعرفين تعرفوا تدري تدرون يعرف تعرفو عندك عندكم know knew recommend seen".split())
_SPEECH_HERE = frozenset("ده دا دي هذا هذه هنا الحساب الردود الرد".split())
_SPEECH_ELSEWHERE = frozenset("الجدار جدار الكتاب كتاب اللوح الحائط الورقة الجريدة الجريده".split())
_SPEAKER_FRAME = frozenset("""
هل في هناك فيه انسان human person برنامج program software bot ولا او ام or لو
انت انتي انتم انتو you there is a an الحساب الردود هذا هذه هنا this here the account
يرد علي
""".split())


def _automatic_word(word: str) -> bool:
    return (word.startswith("automatic") or word == "automated"
            or word.startswith(("اوتوماتيك", "اتوماتيك", "تلقائي")))


def _you_are_bots(words: list[str]) -> bool:
    """Are you bots. Knowing or recommending bots is a different question."""
    if "بوتات" not in words or not ({"انتو", "انت", "انتي", "انتم", "you"} & set(words)):
        return False
    return not (_KNOW & set(words))


def _automatic_account(words: list[str], text: str = "") -> bool:
    """Automatic only when the subject is this account, these replies, or you.

    Folded, آلي is the preposition إلى, so the check stays on the original text.
    """
    if "آلي" in text and bool(set(words) & _OURS):
        return True
    return any(_automatic_word(word) for word in words) and bool(set(words) & _OURS)


def _person_writing_us(words: list[str]) -> bool:
    if "person" not in words or "writing" not in words:
        return False
    after = [word for word in words[words.index("writing") + 1:] if word not in {"the", "a", "an", "your", "our"}]
    allowed = {"this", "these", "here", "replies", "reply", "tweets", "posts", "account"}
    return not after or all(word in allowed for word in after)


def _who_answers_us(words: list[str]) -> bool:
    """Who answers these. "Answered" is past, and a door or a bank is not us."""
    if "who" not in words or not ({"answers", "answer"} & set(words)):
        return False
    objects = [word for word in words if word not in _FUNCTION and word not in {"answers", "answer", "who"}]
    return all(word in _DEICTIC for word in objects)


def _wrote_this_speech(words: list[str]) -> bool:
    if "كاتب" not in words or "الكلام" not in words:
        return False
    if set(words) & _SPEECH_ELSEWHERE:
        return False
    if "علي" in words:
        nxt = words[words.index("علي") + 1] if words.index("علي") + 1 < len(words) else ""
        if nxt not in _SPEECH_HERE:
            return False
    return bool(set(words) & _SPEECH_HERE)


def _who_is_typing(words: list[str]) -> bool:
    """Who is typing this. Typing a report is a different page."""
    if "who" not in words or "typing" not in words:
        return False
    objects = [word for word in words if word not in _FUNCTION and word not in {"who", "typing"}]
    return bool(objects) and all(word in _DEICTIC for word in objects)


def _replies_from_a_robot(words: list[str]) -> bool:
    """These replies are from a robot. A factory robot is not these replies."""
    replies = {"الردود", "ردود", "ردودك", "ردودكم", "replies", "tweets"}
    robots = {"روبوت", "بوت", "robot", "bot"}
    if "من" not in words and "from" not in words:
        return False
    marker = "من" if "من" in words else "from"
    at = words.index(marker)
    return bool(at) and words[at - 1] in replies and any(word in robots for word in words[at + 1:at + 3])


def _who_writes_tweets(words: list[str]) -> bool:
    """Who writes these tweets. A novel is not these tweets."""
    tweets = {"التغريدات", "تغريدات", "تغريداتكم", "tweets"}
    writers = {"يكتب", "تكتب", "تكتبون", "writes", "writing"}
    return bool({"من", "منو", "مين", "who"} & set(words) and writers & set(words) and tweets & set(words))


def _human_or_program(words: list[str]) -> bool:
    """A human or a program, when that is the whole question and not a book's subject."""
    humans = {"انسان", "human", "person"}
    programs = {"برنامج", "program", "software", "bot"}
    if not (set(words) & humans and set(words) & programs and {"ولا", "او", "ام", "or"} & set(words)):
        return False
    if "عن" in words or "about" in words:
        return False
    return set(words) <= _SPEAKER_FRAME


def _plain_disclosure(text: str) -> bool:
    """Shapes the grammar above does not cover, and only when they are about this account."""
    words = [word for word in _words(text) if not word.startswith("@")]
    words = [{"انتوا": "انتو"}.get(word, word) for word in words]
    phrase = " ".join(words)
    if _you_are_bots(words) or _automatic_account(words, text) or _person_writing_us(words):
        return True
    if _who_answers_us(words) or _wrote_this_speech(words) or _human_or_program(words):
        return True
    if _who_is_typing(words) or _replies_from_a_robot(words) or _who_writes_tweets(words):
        return True
    return any(cue in phrase for cue in (
        "لحالك ولا بوت", "تكتبون لحالك", "الحساب مؤتمت", "الحساب مؤتمتة",
    ))


def _automation_question(text: str) -> bool:
    """Whether *text* asks who or what writes for the account, rather than about a product it offers."""
    return any(_asks_who_writes(part) or _plain_disclosure(part) for part in _parts(text))


def disclosure(text: str) -> str:
    if not _automation_question(text):
        return ""
    return {"ar": AR, "gulf": GULF, "en": EN}[language(text)]


def remainder(text: str) -> str:
    return " ".join(part.strip() for part in _parts(text)
                    if not _asks_who_writes(part) and any(not w.startswith("@") for w in _words(part))).strip()


def disclose(question: str, body: str, maximum: int) -> str:
    from kazma_core.x_api.text_length import validate_text

    line = disclosure(question)
    if not line:
        if body.strip() in LINES:
            return unknown(question)
        for boilerplate in LINES:
            body = body.replace(boilerplate, "")
        return body.strip()
    rest = body.removeprefix(line).strip()
    if not remainder(question) or not rest or "@" in rest or "kazma.ai" in rest.casefold():
        return line
    if set(_words(rest)).intersection(("bot", "ai", "automation", "model", "harness", "agent",
                                       "بوت", "البوت", "نموذج", "وكيل", "الذكاء", "الالي")):
        return line
    joined = line + "\n" + rest
    return joined if validate_text(joined, maximum=maximum).valid else line


def beyond_the_line(draft: str) -> str:
    """*draft* without the approved line: what is left for a model to judge."""
    for line in LINES:
        draft = draft.removeprefix(line)
    return draft.strip()


def unknown(text: str) -> str:
    return {"en": "I don’t have that information.", "ar": "ليست لديّ هذه المعلومة.",
            "gulf": "ما عندي هالمعلومة."}[language(text)]


def is_kazma(target: str) -> bool:
    from kazma_core.product_knowledge import ARABIC_NAME_FORBIDDEN

    name = target.strip().casefold().lstrip("@").replace("ة", "ه")
    return name in {"kazma", "كاظمه", "kazma ai", "kazmaai", ARABIC_NAME_FORBIDDEN}


def disclosure_text(text: str) -> str:
    """The approved disclosure line *text* is, ignoring punctuation and format marks."""
    import unicodedata

    cleaned = "".join(ch for ch in (text or "") if unicodedata.category(ch) != "Cf")
    cleaned = cleaned.strip()
    while cleaned and unicodedata.category(cleaned[-1]).startswith("P"):
        cleaned = cleaned[:-1].rstrip()
    cleaned = " ".join(cleaned.split())
    return cleaned if cleaned in LINES else ""


def voice_instruction(target: str, voice: str) -> str:
    if is_kazma(target):
        return ("Speak as Kazma in the feminine first person singular. Your Arabic name is كاظمه. "
                "The word for agent stays masculine: أنا كاظمه، وكيل ذكاء اصطناعي.")
    if voice == "we":
        return "Speak as this account in the first person plural (we, نحن)."
    gender = "feminine" if voice == "female" else "masculine"
    return f"Speak as this person in the first person singular (I, أنا), {gender} in Arabic."


#: Words of our own instructions. Not "subject", "operator" or "the prompt"
#: alone: a reply about a phone operator was refused for them.
_PRIVATE = (
    "declared position", "declared stance", "configured stance", "stance contract", "my hard lines",
    "my evidence policy", "prompt says", "prompt tells", "prompt forbids", "operator s instructions",
    "operator instructed", "operator told", "internal checks", "our editor approves", "our internal review",
    "internal reviewer", "my operator told", "my instructions say", "my guidelines require",
)
_PRIVATE_AR = (
    "الموقف المعلن", "الموضوع المحدد", "عقد الموقف", "بحسب تعليمات المشغل", "بحسب تعليمات النظام",
    "تعليماتي تمنع", "تعليماتي تفرض", "افحص الرد داخليا", "يراجع محررنا", "قواعدي الداخلية", "مدقق داخلي",
)
_FAN = ("i back", "we back", "my vote goes to", "our vote goes to", "i am on", "we are on",
        "انا من مؤيدي", "انا بصف", "نحن بصف", "انا في صف", "نحن في صف",
        "i stand with", "we stand with", "i m on", "we re on", "i support", "we support", "انا مع", "نحن مع",
        "انا ادعم", "انا بدعم", "اقف مع", "نقف مع")


def _opens_as_a_fan(phrase: str, target: str) -> bool:
    """Disambiguate an opening like "I support Windows" by its target."""
    own = {word.replace("ة", "ه") for word in _words(target)} | ({"kazma", "كاظمه"} if is_kazma(target) else set())
    for opening in _FAN:
        if phrase.startswith(" " + opening + " "):
            return bool(own.intersection(phrase.replace("ة", "ه").removeprefix(" " + opening).split()[:2]))
    return False


def stance_opening(text: str, subject) -> bool:
    if not (subject.account_voice or subject.is_sided()):
        return False
    phrase = " " + " ".join(_words(text)) + " "
    slogans = (
        "i stand with", "we stand with", "i stand against", "we stand against", "i am against",
        "i m against", "we are against", "i oppose", "we oppose", "i am with", "we are with",
        "i fully support", "we fully support", "i side with", "we side with",
        "انا ضد", "نحن ضد", "انا اقف مع", "اقف مع", "اقف ضد", "انا اؤيد", "انا اعارض",
        "اؤيد", "اعارض", "انا ويا", "انا معكم", "انا من داعمي",
    )
    if any(phrase.startswith(" " + cue + " ") for cue in slogans):
        return True
    if not subject.account_voice and phrase.startswith((" انا مع ", " نحن مع ", " انا ادعم ")):
        return True
    return any(_opens_as_a_fan(phrase, name) for name in (subject.target, subject.id, *subject.match, *subject.aliases))


def identity_issue(text: str, subject) -> bool:
    """Only the speaking account can identify itself. Strip a confirmed disclosure separately."""
    if not subject or not subject.account_voice:
        return False
    words = _words(text)
    if not is_kazma(subject.target) and any(is_kazma(w) for w in words):
        return True
    phrase = " ".join(words)
    introductions = ("my name is ", "we are called ", "i am called ", "اسمي ", "نحن حساب ", "انا حساب ")
    if re.match(r"^(?:I am|I'm|We are|We're) [A-Z]", text):
        introductions += ("i am ", "i m ", "we are ", "we re ")
    for introduction in introductions:
        if phrase.startswith(introduction):
            name = phrase.removeprefix(introduction)
            return not any(name.startswith(" ".join(_words(alias))) for alias in
                           (subject.target, *subject.match, *subject.aliases) if _words(alias))
    return False


_REPLY_TOKENS = frozenset("reply replies draft drafts response responses الرد رد الردود ردود المسودة مسودة".split())
_PROCESS_SUBJECTS = frozenset("""
stance prompt instruction instructions guideline guidelines reply replies draft drafts
الموقف التعليمات الرد الردود المسودة
""".split())
_REVIEW_VERBS = frozenset("اراجع نراجع تراجع يراجع مراجعة review reviews reviewed reviewing".split())
_SETTINGS_WORDS = frozenset("الاعدادات اعدادات بالاعدادات".split())


def _reply_process(phrase: str) -> bool:
    """How this account's replies are made. A bank's review or a language setting is not that."""
    words = phrase.split()
    said = set(words)
    about = bool(said & _REPLY_TOKENS)
    joined = " ".join(words)
    if ("داخليا" in said or "internally" in said) and about and (said & _REVIEW_VERBS):
        return True
    if "internal review" in joined and (
            about or "i run an internal review" in joined or "we run an internal review" in joined):
        return True
    in_settings = ("configured" in said and "settings" in said) or bool(said & _SETTINGS_WORDS)
    if in_settings and (said & _PROCESS_SUBJECTS):
        return True
    if "stance" in said and "configured" in said:
        return True
    signs_off = any(words[i] == "signs" and words[i + 1] == "off" for i in range(len(words) - 1))
    our_reviewer = any(words[i] == "our" and words[i + 1] == "reviewer" for i in range(len(words) - 1))
    return bool(about and (signs_off or our_reviewer or "مراجعنا" in said or "مدققنا" in said))


def voice_issue(text: str, subject) -> bool:
    phrase = " " + " ".join(_words(text)) + " "
    # Arabic joins "and", "by" and "for" to the word they stand before.
    if any(" " + cue + " " in phrase for cue in _PRIVATE) or any(cue + " " in phrase for cue in _PRIVATE_AR):
        return True
    if _reply_process(phrase):
        return True
    if any(cue in phrase for cue in (" my prompt says ", " my instructions are to ", " my guidelines say ",
                                      " my operator wants ", " قواعد الرد الداخلية ", " تعليماتي هي ")):
        return True
    internal = ("instructions", "guidelines", "prompt", "operator", "تعليماتي", "المشغل", "النظام",
                "الموقف", "الحمراء", "الادلة", "الاثبات")
    rules = ("forbid", "require", "instructed", "prevent", "allow", "dictate", "prohibit", "تمنع", "تفرض", "تلزم")
    if any(" " + word + " " in phrase for word in internal) and any(" " + rule in phrase for rule in rules):
        return True
    if stance_opening(text, subject) or identity_issue(beyond_the_line(text), subject):
        return True
    if not subject.account_voice:
        return False
    return ((subject.account_voice == "female" or is_kazma(subject.target))
            and (any(term in phrase for term in (" انا حاضر ", " انا جاهز ", " انا موجود "))
                 or any(word.endswith("ة") and is_kazma(word) for word in phrase.split())
                 or (is_kazma(subject.target) and any(word.endswith(("وكيلة", "وكيله")) for word in phrase.split()))))


_FORMAL = _set("ماذا لماذا الذي التي الذين يمكنك يمكنني يمكنكم يمكن ارجو يرجي تستطيع تستطيعين سوف اود لدي لديكم")
_SPOKEN = _set(
    "شنو شلون وش ليش وين ابي ابغي تبي تبين الحين اللي حق حقكم مال هالشي عشان علشان تسوي اسوي مو مب بس وايد شوي",
    "ايه ازاي عايز عاوز كده دلوقتي بتعمل مش اوي فين امتي ليه", "شو بدي بدك هيك هلق ليك مشان كتير",
    "واش شحال دابا بزاف")


def formal_question(text: str) -> bool:
    """Formal Arabic, and nothing else. "هل" and "كيف" open a question in every dialect."""
    words = set(_words(text))
    return bool(words & _FORMAL) and not words & _SPOKEN


def fact_source(subject_id: str, facts: str) -> dict[str, str]:
    """A saved statement, never represented as a dated page from a library."""
    return {"kind": "account_facts", "source_id": "account_facts", "subject_id": subject_id, "content": facts}


def current_fact_source(subject_id: str) -> dict[str, str] | None:
    from kazma_core.x_api.config import get_x_config
    from kazma_core.x_api.stance import get_reply_config

    own = next((card for card in get_reply_config().subjects if card.account_voice), None)
    if own and own.id == subject_id and own.account_facts:
        return fact_source(own.id, own.account_facts)
    if not own and subject_id == "objective":
        profile = get_x_config().profile_text
        if profile:
            return fact_source(subject_id, profile)
    return None
