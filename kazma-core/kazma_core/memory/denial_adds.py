"""Whether the user's words leave a held value standing: "not only Ali came"
adds to Ali, it never denies him (K063; the memory plan's W6, step 4b).

A reply of the deep pass may say that Omar replaces Ali. The correction
readers (``event_text.denies``, ``puts_right``) take the "not" of "not only
Ali" for a denial of Ali, and a true fact was closed. :func:`reading` is asked
first, and answers one of three:

* :data:`ADDS`: the message says something beside the value. In English and
  Arabic: "not only Ali" / "مو بس علي"; "not Ali alone" / "مو علي
  بروحه"; "Ali wasn't the only one" / "علي مو الوحيد"; "not limited to Ali" /
  "لم يقتصر على"; "besides Ali" / "غير علي"; "Ali and Omar" / "علي وعمر"; "still at Acme" /
  "ما زلت في زين".
* :data:`UNSURE`: the message neither adds nor denies. A denial undone by
  another ("I didn't forget Ali", "مو صحيح إن علي ما جا"), or one that stands
  only in a question or in quotation marks.
* ``""``: neither, and the readers decide as before.

Two more readers tell what the correction readers miss: a denial by name with
"ما" (:func:`denies_by_name`) and "should be Perth" (:func:`puts_in_its_place`).

**When in doubt nothing is closed.** The words that take a shape back are a
list, and what the list misses leaves both facts, never none: something undone
said of the value ("not only Ali cancelled"), the value denied by name, a
group denied after it ("they both cancelled"), the new value alone ("just
Omar"), or the speaker putting their own words right after the shape ("sorry,
I meant Omar"; "sorry, not only Ali" adds).

A clause at a time, split before folding (folding turns a line break into a
space). Each word is read a fixed number of times: linear.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache
from typing import NamedTuple

__all__ = ["ADDS", "UNSURE", "asks_whether", "denies_by_name", "puts_in_its_place", "reading", "says_beside"]

ADDS = "adds"
UNSURE = "unsure"

#: A word with its apostrophe or Arabic marks, or what ends a clause: stops
#: and commas, a line break, a dash standing alone, an emoji.
_TOKEN = re.compile(r"[\w'\u064b-\u065f\u0670]+|[.,،;؛:!?؟\n\r\u2013\u2014\u2600-\u27bf\U0001f000-\U0001faff]|(?<=\s)-(?=\s)")
_ENDS_SENTENCE = frozenset(".!?؟\n\r")
#: A quotation inside one line.
_QUOTED = re.compile(r"[\"“”«»]([^\"“”«»\n]{1,300})[\"“”«»]|(?<!\w)'((?:[^'\n]|(?<=\w)'(?=\w)){1,300})'(?!\w)")


def _set(english: str, arabic: str) -> frozenset[str]:
    """Words of both languages as the text is compared: folded, lower-cased,
    with no apostrophe."""
    return frozenset(_fold(w) for w in f"{english} {arabic}".split())


@lru_cache(maxsize=4096)
def _fold(word: str) -> str:
    from kazma_core.documents.arabic import fold_for_search

    return fold_for_search(word).lower().replace("'", "")


#: "Only", before the value or after it.
_ONLY = _set("only just merely simply solely exclusively purely", "فقط بس وبس فبس فحسب وحسب وفقط")
#: ... that never means "but" ("مو علي بس عمر" is "not Ali but Omar").
_ONLY_AND_NO_MORE = _set("", "فحسب وحسب وبس")
_ALONE = _set("alone", "بروحي لحالي لوحدي وحدي بمفردي بروحه لحاله لوحده وحده بمفرده بروحها لحالها لوحدها وحدها بمفردها "
                       "بروحهم لحالهم وحدهم لوحدهم")
#: "The only one": "only" before one of these, or one Arabic word.
_THE_ONLY = _set("", "الوحيد الوحيده وحيد الوحيدين")
#: "Not limited to Dubai", "didn't stop at Dubai".
_LIMITED = _set("limited confined restricted stop end ended", "تقتصر يقتصر اقتصر اقتصرت مقتصر مقتصره اكتفي اكتف نكتفي نكتف اكتفيت اكتفينا "
                                                    "وقفت وقفنا نتوقف اتوقف توقفت توقفنا")
#: Two words written as one.
_JOINED = {_fold(k): tuple(map(_fold, v)) for k, v in {
    "موبس": ("مو", "بس"), "مشبس": ("مش", "بس"), "مببس": ("مب", "بس"), "موببس": ("موب", "بس"), "مهوبس": ("مهو", "بس"),
    "مبس": ("مب", "بس"), "مافقط": ("ما", "فقط")}.items()}
#: Negations beside the correction readers' and ``clause_subject``'s.
_MORE_NEGATIONS = _set("without", "مهوب ماهوب مهيب ماهيب موهب مهب مهو ماكان ماكانت ماكو مافيه لسنا لسنه منيب مانا مهي غير "
                                   "ماكانش مكانش ماكنش مكنش ماكانتش مكانتش")
#: "No" and "neither ... nor": they answer or go on, they are no first denial.
_ANSWERS = _set("no nope nor neither", "لا كلا ولا غير")
#: "Too", wherever it stands; "بعد" and "as well" are read by their place.
_TOO = _set("too also additionally plus both", "ايضا كمان وكمان وايضا كذلك وكذلك برضه برضو بردو بعد زايد حتي كلاهما الاثنين "
                                               "الثنين")
#: What follows "بعد" when it is "after": a time, a verb's "ما".
_AFTER_WHAT = re.compile(r"(?:ال|ما$|يوم|اسبوع|شهر|سن[هت]|ساع|كذا|ذلك|هذا|هال|صلا|قليل|شوي|ف?تر|دقا|دقي|ثلاث|كم|نص|ربع|\d)")
_BUT = _set("but", "بل لكن ولكن وانما انما")
#: "Who came", "اللي جا": what is said goes on of the value.
_WHO = _set("who that which", "اللي الذي التي من الي")
_AND = _set("and", "و")
#: "I mixed up Ali and Omar": named together, and only one was meant.
_MIXED = _set("mixed mix confused confuse mistook between meant sorry", "خلطت خربطت لخبطت تلخبطت التبس بين قصدي اقصد غلطت")
#: What may stand between two things joined: "in Kuwait and in Dubai".
_SMALL = _set("the a an my our his her in at to also then was were", "في الي ايضا بعد كان كانوا")
_SMALL_OF_ALONE = _set("on by all his her their its there", "هناك موجود")
#: "Besides Ali"; an Arabic "غير" only as a clause begins ("كلهم جوا غير علي"
#: is "all but Ali").
_BESIDES = _set("besides alongside", "")
_BESIDES_FIRST = _set("", "غير وغير")
_BESIDES_PHRASES = (("in", "addition", "to"), ("more", "than"), ("more", "than", "just"), ("more", "than", "only"),
                    ("as", "well", "as"), ("on", "top", "of"), ("along", "with"), ("together", "with"), *(tuple(map(_fold, p.split())) for p in (
                        "بالإضافة إلى", "بالإضافة ل", "إضافة إلى", "إلى جانب", "علاوة على", "فضلا عن", "زيادة على", "ناهيك عن",
                        "عدا عن", "أكثر من", "أكثر من بس", "أكثر من مجرد", "بما فيهم", "بما فيها", "من بينهم", "من ضمنهم")))
_BESIDES_JOINED = _set("", "بالاضافه اضافه")
#: "I still work at Acme", "ما زلت في زين": it stands, said outright.
_STILL = _set("still", "زلت زال زالت زلنا مازلت مازال مازالت مازلنا لازلت لازال لازالت لازلنا بعدني")
#: "Not always mango", "مو وايد": how often or how much, not whether.
_DEGREE = _set("always often much usually everyday daily all everything", "دايم دايما وايد كثير كثيرا غالبا كل كلش")
#: "Maybe, maybe not", "يمكن": the user does not say.
_MAYBE = _set("maybe perhaps possibly unsure dunno guess sorta kinda", "ربما يمكن احتمال مدري لعل محتمل")
#: A question told as one, with no mark: "was it Ali or Omar".
_ASKS_IT = _set("was is did does do were are am have has had wasnt isnt didnt doesnt dont werent arent", "")
_ASKED_OF = _set("it he she they i we you that this the there my his her", "")
#: ... and one that states first: "Now that I live in Dubai, where ...?".
_STATES_FIRST = _set("since now given because as", "بما بماان لاني لان دام دامني طالما مدام الحين")
#: What a question of its own begins with.
_ASKS_WHAT = _set("what where how which why when who can could should would any",
                  "شنو وين كيف شلون متى ليش منو ممكن ايش ماذا اين وش ايه فين ازاي هل")
_THINKS = _set("think say sure remember recall", "رايك شرايك تتوقع تظن تعتقد تذكر تتذكر")
_HESITATES = _set("hmm hm um uh so and wait ok okay well but", "امم اممم طيب")
#: "Nobody but Ali", "ما قابلت إلا علي".
_EXCEPT = _set("except but besides", "الا غير سوي")
#: The user's own guess or saying, never what happened: "I'm not just guessing".
_SAYING = _set("guessing saying thinking assuming kidding joking making imagining talking",
               "اتوقع اخمن اقول اظن اعتقد تخمين تخمينا امزح اتكلم كلام توقع")
#: Verbs a denial turns into its opposite: "I didn't forget Ali".
_UNDONE_BY_NOT = _set(
    "forget forgetting forgot forgotten miss missed skip skipped deny denying doubt ignore ignored fail failed regret expect "
    "expected know knew realize realise mind refuse exclude",
    "نسيت انسي انس نسينا ننسي فوت فوتت فوتنا افوت افوتت فاتني فاتنا يفتني يفتنا تفتني انكر ننكر انكرت اشك شك نشك ارفض "
    "رفضت تجاهلت اتجاهل ندمت توقعت اتوقع توقعنا دريت ادري عرفت استثني استبعد امانع يفوتني تتجاهل")
#: ... of these only with something said of the value: "I didn't know Ali came".
_KNOWING = _set("know knew", "عرفت دريت ادري")
#: "Impossible to forget Ali", "مستحيل أنسى علي".
_CANNOT = _set("impossible", "مستحيل يستحيل صعب كيف شلون")
#: "No doubt Ali came", "بدون شك".
_NO_DOUBT = re.compile(r"\b(?:no|without(?: a)?|beyond) doubt\b|(?<!\w)(?:لا|ما في|مافي|مافيه|بدون|بلا|ليس هناك|من دون|من غير) "
                       r"(?:اي |ادني )?شك(?!\w)")
#: What a first "not" stands before when it denies a second one: "it's not
#: that I didn't", "مو إني ما".
_OF_A_CLAUSE = _set("that like if mean say said saying claim claimed",
                    "ان اني انه انها اننا انني بانني باني معناه معناته معني يعني القصد")
#: Said of someone, they were not there or it did not happen.
_UNDONE = _set(
    "absent missing cancelled canceled cancel cancels bailed bail declined apologized apologised apologise apologize sick ill "
    "away abroad travelling traveling travel closed shut postponed unavailable busy missed skipped quit left stopped wrong "
    "forgot refused flaked excused",
    "غايب غايبه غائب غائبه غائبا غاب غابت غابوا غابو يغيب اعتذر اعتذرت اعتذروا اعتذرو اعتذرا يعتذر مريض مريضه مرضي مرض مسافر "
    "مسافره مسافرين مسافرا سافر سافرت سافروا مشغول مشغوله مشغولين الغي الغت الغوا الغو التغي التغت ملغي ملغيه انلغت انلغي "
    "مسكر مسكره مسكرين مغلق مغلقه مغلقا مغلقين مغلقان مغلقتان مغلقتين تعذر تعذرت تخلف تخلفت تخلفوا انسحب انسحبت كنسل كنسلت كنسلوا كنسلو طنش "
    "هون هونت هونوا تاجل تاجلت غلط خطا سحب سحبت سحبوا سحبو رفض رفضت رفضوا")
#: Being there, which a denial takes away: "they didn't come".
_THERE = _set(
    "came come comes coming show showed shown make made attend attended there join joined go went gone arrive arrived "
    "happen happened turn turned present appear appeared meet met see saw seen visit visited work",
    "جا جاء جات جت جو جوا جاو جاوا جاءت جاءوا جاؤوا اجا اجي اجت اجو اجوا يجي تجي يجون يجو يجيون يات ياتي تات تاتي ياتوا ياتيا "
    "حضر حضرت حضروا حضرا يحضر تحضر يحضروا يحضرا يحضرون موجود موجوده موجودين كان كانت كانوا وصل وصلت وصلوا يصل صار "
    "صارت حصل طلع طلعت راح راحت راحوا وجد ظهر ظهرت ظهروا")
_UNDONE_OR_THERE = _UNDONE | _THERE
#: ... with whom it reached written onto it, and Egyptian's "ش" ("ما وصلتنيش").
_THERE_AR = re.compile(r"[وف]?[يتن]?(?:وصل|حضر|جا|جي|كان)(?:ت|و|وا)?(?:ني|نا|ه|ها|هم)?ش?$")
#: "I (didn't) attend it", "we saw him": the value written onto the verb.
_OF_IT_AR = re.compile(r"\w{2,8}(?:ت|نا)(?:ه|ها|هم)$")
#: An Egyptian denial of a verb in one word: "ماجاش", "مرحتش".
_NOT_AR = re.compile(r"ما?(?:جا|جت|رح|شف|قابل|حضر|كان|زر|شر|اشتر|استلم|وصل|حصل)\w{0,6}ش$")
#: "I met", "we went to", "I bought": of what a list of events holds. "ما
#: عزمت علي" ("I didn't invite Ali") denies no meeting.
_MINE_AR = re.compile(r"(?:شف|قابل|التقي|لقي|رح|زر|حضر|سافر|وصل|شري|اشتري|خذي|اخذ|استلم|طلب|جي|اجي|اشتغل|سكن|استخدم|"
                      r"دخل|مري|نزل|ركب|صادف|كلم|جلس|قعد|تغدي|تعشي|اكل|شرب|جرب|قري|لعب|تفرج|حجز|درس|سجل)(?:ت|نا)$")
#: Of these, what leaves no doubt beside the value: "I skipped the gala".
_CALLED_OFF = _set("skipped cancelled canceled absent bailed flaked", "غاب غابت غايب غايبه غائب كنسل كنسلت كنسلنا اعتذر اعتذرت "
                                                                   "طنشت طوفت فوتت التغت التغي انلغي انلغت")
#: What may follow a clause's last word and change nothing of it.
_AFTER_ALL = _set("it that this on us me today yesterday yet anymore any more now either again too also at all then",
                  "امس اليوم البارح الحين بعد عنا عني ابدا اصلا مره")
#: "I don't have a drone": what a denial takes away of a thing.
_HAVING = _set("have had has got get own buy bought receive received use", "عندي عندنا اخذت شريت اشتريت")
#: More than one, or the value again by a pronoun.
_GROUP = _set("they them both all everyone everybody none neither nobody either he she him her noone each",
              "هم الثنين الاثنين ثنينهم الثنتين كلهم كلاهما كليهما كلتاهما كلهن كلها جميعهم الجميع محد ماحد احد منهم منهما هو هي "
              "عنهم كلنا كله الكل")
_NOBODY = _set("none neither nobody noone", "محد ماحد")
#: "Take Ali out", said of what Kazma holds.
_DELETE = _set("delete remove erase", "امسح امسحي احذف احذفي شيل شيلي الغ امح تمسح تمسحي تحذف تحذفي تشيل تشيلي")
#: "Keep Ali and add Omar".
_KEEP = _set("keep", "خل خلي ابق ابقي احتفظ احتفظي")
#: "I met Omar instead" -- never "instead of yesterday".
_INSTEAD = _set("instead", "بداله بدالها بدله بدلها مكانه مكانها")
#: The value by a pronoun: "not only him", "مو بس هو".
_THAT_ONE = _set("him her them that this it there he she they those these", "هو هي هم هذا هذي هذه كذا هناك هنا هناك ذلك كذه")
#: A change from one thing to another, whatever else is said.
_SWITCHED = _set(
    "switched switch moved move changed change replaced replace left quit stopped anymore longer instead swapped dropped "
    "relocated resigned",
    "بدلت غيرت حولت تحولت انتقلت نقلت بدلنا انتقلنا نقلنا تركت بطلت وقفت استقلت عدت بدل بدال بدلا استبدلت خليت هجرت")
#: A question's own answer: "Not Ali, Omar, remember?".
_TAG = _set("remember right ok okay yeah yes no correct got it you know see understood please alright clear",
            "صح صحيح تذكر تتذكر اوكي اوك فاهم فهمت زين تمام مو كذا كذه ها طيب مفهوم واضح ماشي مب جذي صج")
#: "Can you fix it?" asks for something; what it says is the user's own.
_REQUESTS = _set("can could would will please may", "ممكن تقدر تكدر تقدرين لو فيك بليز عادي يمديك هلا")
#: "ما" before these denies nothing, or no meeting: "ما قصر علي".
_MA_IDLE = _set("", "قصر قصرت شاء زال زلت زالت عدا دام دامت يقصر تقصر ينعاف")

#: How far a word of a shape is looked for past the one before it, in words.
_REACH = 5


@lru_cache(maxsize=1)
def _negations() -> frozenset[str]:
    from kazma_core.memory import clause_subject, event_text

    readers = {_fold(w) for w in event_text._DENIALS_AR_RAW} | {_fold(w) for w in event_text._DENIALS_EN}
    # Words that put right and deny nothing by themselves.
    readers -= _set("actually correct instead rather nope", "بل الصحيح")
    return frozenset(readers | {_fold(w) for w in clause_subject._NEGATIONS} | _MORE_NEGATIONS)


def _alone(words: list[str], at: int) -> bool:
    """"Alone", "بروحه", "by himself", "on her own" -- never "Ali himself"."""
    return words[at] in _ALONE or (at > 0 and words[at - 1] == "by" and words[at].endswith(("self", "selves"))) or (
        at > 1 and words[at] == "own" and words[at - 2] == "on")


def _often(words: list[str], at: int) -> bool:
    """A word of how often or how much right after a denial, never "at all"."""
    return words[at] in _DEGREE and words[at - 1] != "at"


def _is(word: str, words: frozenset[str]) -> bool:
    """Whether *word* is one of *words*, "و"/"ف" written onto it or not."""
    return word in words or (len(word) > 2 and word[0] in "وف" and word[1:] in words)


def _denial(word: str) -> bool:
    return _is(word, _negations())


def _first_denial(word: str) -> bool:
    return _denial(word) and not _is(word, _ANSWERS)


def _denies_at(words: list[str], at: int) -> bool:
    """Whether word *at* is a denial that opens a shape: "لا" only right
    before a verb of the present ("لا أقيم", "لا يقتصر"), and "impossible"
    only right before one a denial undoes ("مستحيل أنسى")."""
    word, after = words[at], words[at + 1] if at + 1 < len(words) else ""
    if (word, after) in (("no", "way"), ("how", "could"), ("how", "can")):  # "no way I'd forget Ali"
        return any(w in _UNDONE_BY_NOT for w in words[at + 2:at + 5])
    if word == "far" and after == "from":
        return words[at + 2:at + 3] != [] and words[at + 2] in _ONLY
    if _is(word, _CANNOT):
        return any(w in _UNDONE_BY_NOT for w in words[at + 1:at + 3])
    if word in ("لا", "ولا"):
        return after in _UNDONE_BY_NOT or (len(after) >= 3 and after[0] in "ايتن" and not after.startswith("ال")
                                           and after != "احد")
    return _first_denial(word)


class _Clause(NamedTuple):
    words: list[str]
    old: list[bool]  #: the held value's words
    new: list[bool]  #: the new value's words
    end: str  #: what ended it
    sentence: int


class _Shape(NamedTuple):
    clause: int
    said: tuple[str, ...]  #: what the clause says of the value, the shape's own words left out
    adds: bool


def _split(text: str, old: Iterable[str], new: Iterable[str]) -> list[_Clause]:
    """The clauses of *text* that hold a word."""
    out: list[_Clause] = []
    words: list[str] = []
    raw: list[str] = []
    sentence = 0
    olds, news = tuple(old), tuple(new)

    def close(end: str) -> None:
        if words:
            out.append(_Clause(list(words), [_names(olds, r) for r in raw], [_names(news, r) for r in raw], end,
                               sentence))
            words.clear()
            raw.clear()

    for m in _TOKEN.finditer(text):
        token = m.group()
        if not (token[0].isalnum() or token[0] in "_'"):
            if words:
                close(token)
            elif out and token in "?؟":
                out[-1] = out[-1]._replace(end=token)
            sentence += token in _ENDS_SENTENCE
            continue
        for word in _JOINED.get(_fold(token), (_fold(token),)):
            words.append(word)
            raw.append(token)
    close("")
    return out


@lru_cache(maxsize=4096)
def _names(wanted: tuple[str, ...], word: str) -> bool:
    """Whether the word as written is one of the value's. "على" (on) is not
    the name "علي" it folds to."""
    from kazma_core.memory.event_text import words_said
    from kazma_core.memory.name_alphabets import same_name

    return bool(wanted) and word != "على" and (
        bool(words_said(wanted, word)) or (len(wanted) == 1 and same_name(wanted[0], word)))


def _too(words: list[str], at: int) -> bool:
    """Whether word *at* says "too"."""
    word = words[at]
    if word == "well":
        return at > 0 and words[at - 1] == "as" and words[at + 1:at + 2] != ["as"]
    if word == "بعد":
        return at + 1 == len(words) or not _AFTER_WHAT.match(words[at + 1])
    if word == "too":  # "too tired"
        return at + 1 == len(words) or words[at + 1] not in ("tired", "late", "busy", "much", "many", "early", "far")
    return word in _TOO


def _says_too(words: list[str]) -> bool:
    return any(_too(words, i) for i in range(len(words)))


def _phrase_before(words: list[str], at: int) -> bool:
    """Whether "in addition to", "بالإضافة إلى" stand right before word *at*,
    an article between them or not, or open the clause a few words before it
    ("in addition to my job at Acme")."""
    return any((end >= len(p) and tuple(words[end - len(p):end]) == p) or (
        end == at and at <= len(p) + _REACH and tuple(words[:len(p)]) == p)
        for end in (at, at - 1) for p in _BESIDES_PHRASES)


def _said_shape(words: list[str], old: list[bool], new: list[bool]) -> tuple[tuple[str, ...], bool] | None:
    """``(what the clause says beside the shape, whether it adds)`` of the
    first shape in the clause that leaves the value standing, else None."""
    n = len(words)
    first_old = next((i for i in range(n) if old[i]), None)
    denial = next((i for i in range(n) if _denies_at(words, i)), None)
    if first_old is not None and _still_of_the_value(words, old) and not any(
            _is(w, _UNDONE) or (_first_denial(w) and not _is(words[min(i + 1, n - 1)], _STILL))
            for i, w in enumerate(words)):
        return (), True
    if denial is None:
        # "لا فقط علي بل عمر", "لا علي فحسب": a "لا" beside "only" denies.
        denial = next((i for i in range(n - 1) if words[i] in _ANSWERS and (
            words[i + 1] in _ONLY or any(w in _ONLY_AND_NO_MORE for w in words[i + 1:i + _REACH]))), None)
    if denial is not None:
        found = (_not_only(words, old, new, denial) or _the_only_one(words, old, denial)
                 or _value_only(words, old, new, denial) or _value_not_only(words, old, new, denial)
                 or _undone_denial(words, old, denial))
        if found:
            return found
    if first_old is None:
        return None
    if denial is None and any(w in _KEEP and any(old[i + 1:i + 4]) for i, w in enumerate(words)):
        return (), True
    before = words[first_old - 1] if first_old else ""
    if before in ("the", "a", "an", "my") and first_old > 1:
        before = words[first_old - 2]
    if (before in _BESIDES or _phrase_before(words, first_old) or words[0] in _BESIDES_JOINED
            or (first_old <= _REACH and words[0] in _BESIDES)
            or (first_old in (1, 2) and words[0] in _BESIDES_FIRST)):
        return tuple(words[first_old + 1:]), True
    if denial is None and _joined(words, old, new):
        return tuple(w for i, w in enumerate(words) if not old[i]), True
    return None


def _still_of_the_value(words: list[str], old: list[bool]) -> bool:
    """Whether a "still" says the value stands: before it ("still at Acme",
    "ما زلت في زين") or closing the clause ("Acme still"). "Chapter seven is
    still just headings" says something else of it."""
    for at in (i for i, w in enumerate(words) if _is(w, _STILL)):
        if any(old[at + 1:]) or all(w in _SMALL_OF_ALONE or _is(w, _TOO) for w in words[at + 1:]):
            return True
    return False


def _joined(words: list[str], old: list[bool], new: list[bool]) -> bool:
    """"Ali and Omar", "علي وعمر", "Omar was with Ali": one is joined to the
    other, with no word between that says more ("left Acme and joined Beta")."""
    olds, news = [i for i, x in enumerate(old) if x], [i for i, x in enumerate(new) if x]
    if not olds or not news or olds[0] == news[0]:
        return False
    first, second = (olds[-1], news[0]) if olds[0] < news[0] else (news[-1], olds[0])
    between = words[first + 1:second]
    if not 0 < second - first <= 4 or any(_is(w, _SWITCHED) or _is(w, _MIXED) for w in words):
        return False
    link = [w for w in between if w not in _SMALL]
    return link in (["and"], ["with"], ["و"], ["مع"], ["ويا"]) or (
        not link and len(words[second]) > 2 and words[second][0] == "و" and not words[second].isascii())


def _not_only(words: list[str], old: list[bool], new: list[bool], at: int) -> tuple[tuple[str, ...], bool] | None:
    """"Not only (did I meet) Ali", "ما قابلت بس علي", "wasn't limited to
    Dubai", "ما قابلت إلا علي"."""
    only = next((i for i in range(at + 1, min(len(words), at + 1 + _REACH))
                 if words[i] in _ONLY or words[i] in _LIMITED or words[i] in _EXCEPT), None)
    if only is None or any(old[at + 1:only]):
        return None
    if words[only] == "only" and words[only - 1] in ("the", "my", "our"):
        return None  # "not the only one": read by _the_only_one
    value = next((i for i in range(only + 1, min(len(words), only + 2 + _REACH)) if old[i]), None)
    if value is None:
        if only + 1 < len(words) and words[only + 1] in _THAT_ONE and words[only] in _ONLY:
            value = only + 1
        else:
            return None
    gap = words[only + 1:value]
    if any(w in _SAYING for w in (*words[at + 1:only], *gap)):
        return None
    if words[only] in _EXCEPT and any(new[at + 1:only]):
        return None  # "not Omar but Ali"
    if words[only] in _EXCEPT:
        return (*gap, *words[value + 1:]), False
    return (*words[at + 1:only], *gap, *words[value + 1:]), True


def _the_only_one(words: list[str], old: list[bool], at: int) -> tuple[tuple[str, ...], bool] | None:
    """"Ali wasn't the only one", "Dubai wasn't the only stop", "مو علي
    الوحيد", "he wasn't the only one"."""
    one = next((i for i in range(at + 1, min(len(words), at + 2 + _REACH)) if words[i] in _THE_ONLY
                or (words[i] == "only" and words[i - 1] in ("the", "my", "our"))), None)
    if one is None or not (any(old) or any(w in _THAT_ONE for w in words[:one])):
        return None
    return tuple(words[one + 1:]), True


def _value_only(words: list[str], old: list[bool], new: list[bool], at: int) -> tuple[tuple[str, ...], bool] | None:
    """"Not Ali only", "ما شفت علي بروحه", "ليس علي فقط بل عمر". "Not Ali just
    Omar" and "ما جا علي بس عمر جا" ("but Omar did") put right: after the
    "only" nothing may follow but what adds."""
    value = next((i for i in range(at + 1, min(len(words), at + 1 + _REACH)) if old[i]), None)
    if value is None:
        return None
    while value + 1 < len(words) and old[value + 1]:
        value += 1
    only = next((i for i in range(value + 1, min(len(words), value + 4))
                 if (_alone(words, i) and _of_the_value(words, value, i))
                 or (words[i] in _ONLY and (i < value + 3 or words[value + 1] in _WHO))), None)
    if only is None or any(new[at + 1:only]) or any(_is(w, _BUT) for w in words[value + 1:only]):
        return None
    rest = words[only + 1:]
    if rest and words[only] in _ONLY - _ONLY_AND_NO_MORE:
        joined = rest[0] in _AND or (rest[0][0] == "و" and len(rest[0]) > 2)
        if new[only + 1] and not joined:
            # "مو علي بس عمر بعد" adds; "مو علي بس عمر واخوه بعد" is "not Ali but
            # Omar, and his brother too".
            named = next((i for i, w in enumerate(new[only + 1:]) if not w), len(rest))
            if not (rest[named:] == ["as", "well"] or (named < len(rest) and rest[named] != "plus" and _too(rest, named))):
                return None
        elif not (joined or rest[0] in _BUT or rest[0] in _WHO or _says_too(rest)):
            return None
    return (*words[at + 1:value], *rest), True


def _of_the_value(words: list[str], value: int, at: int) -> bool:
    """Whether the "alone" at *at* is said of the value: "wasn't Lucia on her
    own" -- never "it wasn't Ali I was alone with Omar", "ما قابلت علي كنت
    بروحي", or "مو علي وحده ثانيه" ("another one")."""
    if any(w not in _SMALL_OF_ALONE for w in words[value + 1:at]):
        return False
    return not (at + 1 < len(words) and words[at + 1].startswith("ثاني"))


def _value_not_only(words: list[str], old: list[bool], new: list[bool],
                    at: int) -> tuple[tuple[str, ...], bool] | None:
    """The value first: "Ali wasn't there by himself", "علي ما كان بروحه",
    "Ali not only, Omar", "the jacket isn't all I bought", "علي مو دايم"."""
    if not any(old[:at]):
        return None
    for i in range(at + 1, min(len(words), at + 1 + _REACH)):
        if new[i]:
            return None
        if (_alone(words, i) or (words[i] in _ONLY and i + 1 == len(words))
                or (i <= at + 2 and _often(words, i))):
            return tuple(words[i + 1:]), True
    return None


def _undone_denial(words: list[str], old: list[bool], at: int) -> tuple[tuple[str, ...], bool] | None:
    """A denial another one undoes: "I didn't forget Ali", "it's not that I
    didn't meet Ali", "مو صحيح إن علي ما جا"."""
    if not any(old):
        return None
    reach = range(at + 1, min(len(words), at + 1 + _REACH))
    if any(_is(words[i], _DELETE) and any(old[i + 1:i + 4]) for i in range(at + 1, min(len(words), at + 3))):
        return (), True  # "don't delete Ali"
    turned = next((i for i in reach if words[i] in _UNDONE_BY_NOT), None)
    if turned is not None and words[turned] in _KNOWING and old[-1]:
        return None  # "I don't know a word of Swedish"
    if turned is not None and any(old[turned + 1:turned + 2 + _REACH]) and not any(old[at + 1:turned]):
        return tuple(words[turned + 1:]), False
    if any(_often(words, i) for i in range(at + 1, min(len(words), at + 3))):
        return (), False  # "not always mango"
    clause = next((i for i in reach if words[i] in _OF_A_CLAUSE), None)
    second = next((i for i in range(at + 1, len(words)) if _first_denial(words[i])), None)
    if second is None or (words[second][0] == "و" and words[second][1:] in _negations()):
        return None
    return ((), False) if second == at + 1 or (clause is not None and clause < second) else None


def _undone(words: Iterable[str], *, of_it: bool = True) -> bool:
    """Whether *words* say it did not happen: a denial or a word of
    :data:`_UNDONE`, not the two together ("didn't miss it"). *of_it*: "ما
    زرناه" is "we didn't visit it"; right after a shape it is "what we
    visited" ("ليست القلعة وحدها ما زرناه")."""
    said = list(words)
    denied = any(_first_denial(w) for w in said)
    undone = any(_is(w, _UNDONE) for w in said)
    return undone != (denied and (undone or any(_there(w) or (of_it and _OF_IT_AR.match(w)) for w in said)))


def _of_a_group(words: list[str]) -> bool:
    return any(_is(w, _GROUP) or _OF_IT_AR.match(w) or (not w.isascii() and _is(w, _UNDONE_OR_THERE)
                                                                and w.endswith(("وا", "و", "ون", "ين")))
               for w in words)


def _alone_said(clause: _Clause) -> bool:
    """Whether the clause says the new value alone: "just Omar", "عمر بس",
    "عمر بروحه". A clause-opening "بس" is "but", and "not just Omar" adds."""
    words, new = clause.words, clause.new
    if _says_too(words) or not any(new) or any(_first_denial(w) for w in words):
        return False
    first = new.index(True)
    last = len(new) - 1 - new[::-1].index(True)
    if last + 1 < len(words) and (words[last + 1] in _ONLY or _alone(words, last + 1)
                                  or (words[last + 1] == "by" and last + 2 < len(words) and _alone(words, last + 2))):
        return words[last + 1] not in ("بس", "just") or last + 2 == len(words)
    near = [i for i in range(max(0, first - 3), first) if words[i] in _ONLY and words[i + 1] not in ("as", "like")]
    return bool(near) and not (near[0] == 0 and words[0] in ("بس", "وبس"))


def _taken_back(clauses: list[_Clause], shapes: dict[int, _Shape]) -> bool:
    """Whether the message takes back the first shape's reading."""
    at = min(shapes)
    if _undone(shapes[at].said, of_it=False):
        return True
    for n, clause in enumerate(clauses):
        if n in shapes:
            continue
        words = clause.words
        if any(clause.old) and _undone(words):
            return True
        if any(clause.old) and any(_first_denial(words[i]) and any(clause.old[i + 1:i + _REACH])
                                   for i in range(len(words))):
            return True
        if n <= at:
            continue
        if any(_is(w, _DELETE) for w in words) and any(clause.old):
            return True
        if _undone(words) and (_of_a_group(words) or (n == at + 1 and _says_too(words)) or "either" in words):
            return True
        if any(_is(w, _NOBODY) for w in words) and any(_there(w) for w in words):
            return True
        if any(words[i] in _EXCEPT and clause.new[i + 1] and any(_first_denial(w) for w in words[:i])
               for i in range(len(words) - 1)):
            return True  # "ما حضرت إلا عرس فجر": the new value and no other
        if words[0] == "يعني" and clause.new[1:2] == [True]:
            return True  # "يعني عمر": "I mean Omar"
        if (shapes[at].adds and _alone_said(clause)) or (words[-1] in _INSTEAD and any(clause.new)):
            return True
    return _restated(clauses, at)


def _but_the_new(clauses: list[_Clause], at: int) -> bool:
    """"مو علي بس، عمر": a last "بس" before the new value alone is "but"."""
    words = clauses[at].words
    return (words[-1] == "بس" and any(clauses[at].old) and len(clauses) == at + 2 and all(clauses[at + 1].new))


#: A speaker putting their own words right, beside the correcting words:
#: every form of "قصد", "I meant", "that is", "hold on"; "wait" and "لحظة" as
#: a clause begins, never "wait for" or "في لحظة".
_RESTATING = re.compile(r"\b(?:i mean|i meant|hold on|on second thought|never ?mind|strike that|take that back)\b"
                        r"|(?<!\w)انسي? (?:اللي|الي|ما) قلت"
                        r"|(?:^|[.,،;؛!?؟] )(?:that is|wait)\b(?! (?:till|until|for|to|right|why|how)\b)"
                        r"|(?<!\w)[وف]?(?:ال)?(?:م|[اني])?قصو?د(?:ي|ت|ه|نا)?(?!\w)|(?<!\w)[وف]?(?:اعني|عنيت|بالاحري|بالاصح|الادق|"
                        r"سوري|استدرك)(?!\w)|(?:^|[.,،;؛!?؟] )لحظه(?!\w)")


def _restated(clauses: list[_Clause], at: int) -> bool:
    """Whether the speaker puts their own words right after clause *at*."""
    from kazma_core.memory.event_text import _CORRECTING_PHRASES, _CORRECTING_EN, _CORRECTING_AR_RAW, _NOTHING_WRONG

    later = "".join(f"{' '.join(c.words)}{c.end if c.end in '.,،;؛!?؟' else ','} " for c in clauses[at + 1:])
    later = _NOTHING_WRONG.sub(" ", later)
    correcting = frozenset(_CORRECTING_EN | {_fold(w) for w in _CORRECTING_AR_RAW})
    return (any(_is(w, correcting) for w in re.findall(r"\w+", later))
            or bool(_RESTATING.search(later) or _CORRECTING_PHRASES.search(later)))


def _unsure_sentences(clauses: list[_Clause]) -> set[int]:
    """The sentences that ask: they end in a question mark, or begin with
    "هل". Not a statement with a tag ("Not Ali, Omar, remember?"), nor a
    request ("Can you make it Omar, not Ali?")."""
    by: dict[int, list[_Clause]] = {}
    for clause in clauses:
        by.setdefault(clause.sentence, []).append(clause)
    out = set()
    for sentence, said in by.items():
        first = said[0].words[0]
        if first in _REQUESTS or first in _STATES_FIRST:
            continue
        asks = said[-1].end in ("?", "؟") or first in ("هل", "اليس") or _asks_unmarked(
            [w for c in said[:2] for w in c.words])
        if asks and _asks_of_something_else(said):
            continue
        tagged = len(said) > 1 and len(said[-1].words) <= 3 and all(w in _TAG for w in said[-1].words)
        if asks and not tagged:
            out.add(sentence)
    return out


def _asks_of_something_else(said: list[_Clause]) -> bool:
    """"I left Acme, where should I look for a job?": a statement, and a
    question that names neither value -- never "It wasn't Ali, what do you
    think?"."""
    first, last = said[0].words, said[-1]
    return (len(said) > 1 and len(last.words) > 1 and _is(last.words[0], _ASKS_WHAT) and not any(last.old)
            and not any(last.new) and not any(_is(w, _THINKS) for w in last.words)
            and not _is(first[0], _ASKS_WHAT) and first[0] not in ("هل", "اليس") and not _asks_unmarked(first))


def _it_was(clause: _Clause) -> bool:
    """"It was Omar", "كان عمر": the answer to the speaker's own question."""
    return clause.words[0] in ("it", "its", "that", "كان", "كانت", "طلع") and any(clause.new[1:4])


def _answered(rest: list[_Clause], asked: int) -> bool:
    """Whether the user answers their own question with the new value: "It was
    Omar", or after the sentence *asked*, "You have me down as speaking
    Norwegian? Danish is what I speak" -- not "منو قال إني مو ساكن بحولي؟
    للحين فيها، الفنطاس بيت أخوي"."""
    if any(_it_was(c) for c in rest):
        return True
    return any(any(c.new) and c.sentence > asked for c in rest) and not _maybe(rest) and not any(
        _is(w, _STILL) or w == "للحين" for c in rest for w in c.words)


def _asks_unmarked(words: list[str]) -> bool:
    """"hmm was it Ali I met or Omar": a question with no mark."""
    while words and words[0] in _HESITATES:
        words = words[1:]
    return len(words) > 1 and words[0] in _ASKS_IT and words[1] in _ASKED_OF


def _maybe(clauses: list[_Clause]) -> bool:
    """Whether the user says they do not know: "maybe" beside one of the
    values, or as a clause of its own ("Ali, hmm, maybe, maybe not"), and no
    firm denial of the held one."""
    hedged = [any(_is(w, _MAYBE) for w in c.words) or "sort of" in " ".join(c.words) or "kind of" in " ".join(c.words)
              for c in clauses]
    if any(any(c.old) and not maybe and any(_first_denial(w) for w in c.words)
           for c, maybe in zip(clauses, hedged, strict=True)):
        return False  # "It wasn't Ali, maybe you misheard"
    return any(maybe and (any(c.old) or any(c.new) or len(c.words) <= 4)
               for c, maybe in zip(clauses, hedged, strict=True))


def _of_a_message(user_text: str, value: str, new: str) -> tuple[str, list[_Clause]]:
    """The user's own words without a quotation that denies something, and
    their clauses."""
    from kazma_core.memory.event_text import own_text, value_words, words_said

    olds, news = value_words(value), value_words(new) if new else []
    # "a blue lamp" and "a red lamp" are told apart by what they do not share.
    in_both = (words_said(olds, new), words_said(news, value))
    olds, news = [w for w in olds if w not in in_both[0]] or olds, [w for w in news if w not in in_both[1]]
    own = own_text(user_text or "").replace("’", "'")
    return own, _split(own, olds, news)


def _without_quoted_denials(own: str) -> str:
    def blank(m: re.Match[str]) -> str:
        return " " if any(_denial(_fold(t)) for t in _TOKEN.findall(m[1] or m[2])) else m[0]

    return _QUOTED.sub(blank, own)


def _says_no(text: str, value: str, new: str) -> bool:
    """Whether *text* corrects or denies, to the readers."""
    from kazma_core.memory.event_text import denies, no_then

    return bool(text.strip()) and (denies(text, value) or denies_by_name(text, value) or no_then(text, new))


def reading(user_text: str, value: str, new: str = "") -> str:
    """How the user's message treats the held *value* when a reply says *new*
    replaces it: :data:`ADDS`, :data:`UNSURE`, or ``""`` when the correction
    readers decide."""
    from kazma_core.memory.event_text import value_words

    if not user_text or not value_words(value or ""):
        return ""
    own, clauses = _of_a_message(user_text, value, new)
    if not any(any(c.old) or any(w in _THAT_ONE for w in c.words) for c in clauses):
        return ""
    stated = _without_quoted_denials(own)
    asked = _unsure_sentences(clauses)
    if stated != own:
        _own, clauses = _of_a_message(stated, value, new)
        asked = _unsure_sentences(clauses)
        if not any(any(c.old) or any(c.new) for c in clauses) or not _says_no(stated, value, new):
            return UNSURE
    if asked:
        rest = [c for c in clauses if c.sentence not in asked]
        asks_of_it = any(any(c.old) or any(c.new) for c in clauses if c.sentence in asked)
        if asks_of_it and not _answered(rest, max(asked)) and not _says_no(
                "".join(" ".join(c.words) + (c.end or ".") + " " for c in rest), value, new):
            return UNSURE
        clauses = rest
    shapes = {n: _Shape(n, *found) for n, c in enumerate(clauses)
              if (found := _said_shape(c.words, c.old, c.new)) is not None}
    for n, clause in enumerate(clauses):
        # "Ali, not only. Omar": the "not only" is a clause of its own.
        bare = [w for w in clause.words if w not in ("really", "exactly")]
        if n not in shapes and len(bare) == 2 and _first_denial(bare[0]) and bare[1] in _ONLY:
            shapes[n] = _Shape(n, (), True)
    if not shapes:
        folded = " ".join(w for c in clauses for w in c.words)
        named = any(any(c.old) for c in clauses)
        return UNSURE if named and (_NO_DOUBT.search(folded) or _maybe(clauses)) else ""
    if _taken_back(clauses, shapes) or _but_the_new(clauses, min(shapes)):
        return ""
    return ADDS if any(s.adds for s in shapes.values()) else UNSURE


def _switched(clauses: list[_Clause]) -> bool:
    return any(_is(w, _SWITCHED) for c in clauses for w in c.words)


def asks_whether(user_text: str, value: str, new: str) -> bool:
    """Whether an :data:`UNSURE` message speaks of the held *value* of a fact
    that holds one, and tells of no change: "Wasn't it Beta, not Acme?".
    "Where do I eat in Dubai?" never mentions the home held."""
    _own, clauses = _of_a_message(user_text, value, new)
    return any(any(c.old) for c in clauses) and not _switched(clauses)


def says_beside(user_text: str, value: str, new: str) -> bool:
    """Whether the user tells *new* with a "too" and neither denies *value*
    nor says they changed from it: "I use emacs as well", "أشتغل في أوريدو
    بعد". Not "again": the same thing once more is no second one."""
    if not user_text or not new:
        return False
    own, clauses = _of_a_message(user_text, value, new)
    if _switched(clauses) or _says_no(own, value, new):
        return False
    return any(any(c.new) and _says_too(c.words) for c in clauses)


def denies_by_name(user_text: str, value: str) -> bool:
    """Whether a denial the readers do not read denies *value* by name: a "ما"
    before a verb ("علي ما جا", "ما شفت علي", "ما رحنا دبي"), Egyptian's
    "ماجاش", or "the passport hasn't come", "I couldn't meet Ali". The readers
    leave "ما" out, for it is "what" as often ("بعد ما", "ما شاء الله"): here
    only before a verb of being there, or one of "I" or "we", in a clause that
    names the value."""
    from kazma_core.memory.clause_subject import _WHAT_AFTER

    _own, clauses = _of_a_message(user_text or "", value, "")
    owners = frozenset(f"{_fold(w)}s" for w in value.split())
    for clause in clauses:
        words, old = clause.words, clause.old
        if not any(old) or _said_shape(words, old, clause.new) is not None:
            continue
        if any(_owns(words, old, i, owners) for i in range(len(words))):
            continue  # "I didn't see Ali's message" says nothing of Ali
        if _called_off(words, old):
            return True
        for i, word in enumerate(words):
            near = any(old[max(0, i - 3):i])
            if _NOT_AR.match(word) and (near or any(old[i + 1:i + 2 + _REACH])):
                return True
            if i + 1 == len(words) or not _first_denial(word) or (i and words[i - 1] in _WHAT_AFTER):
                continue
            verb, ma = words[i + 1], word in ("ما", "وما", "فما", "لم", "ولم")
            if verb in _MA_IDLE or verb in _UNDONE_BY_NOT:
                continue
            there = _there(verb) or (verb == "بين" and words[i + 2:i + 3] in ([], ["اصلا"], ["ابد"], ["ابدا"]))
            mine = ma and bool(_MINE_AR.match(verb))
            after = any(old[i + 2:i + 2 + _REACH])
            if (there and near) or ((_there(verb) or mine) and after) or (
                    verb in _HAVING and after and _ends_with_it(words, old)):
                return True
    return False


def _owns(words: list[str], old: list[bool], at: int, owners: frozenset[str]) -> bool:
    """Whether word *at* is the value's possessive, of something that is not
    the value: "Ali's message"."""
    return old[at] and at + 1 < len(words) and not old[at + 1] and words[at] in owners


def _ends_with_it(words: list[str], old: list[bool]) -> bool:
    """Whether the clause ends with the value: "I don't have a drone (yet)",
    never "I don't have a drone licence", nor "ما عندي رقم علي"."""
    last = len(old) - 1 - old[::-1].index(True)
    first = old.index(True)
    before = words[first - 1] if first else ""
    rest = words[last + 1:]
    return (not rest or _denial(rest[0]) or all(w in _AFTER_ALL for w in rest)) and (before.isascii() or _denial(before) or before in _HAVING)


def _called_off(words: list[str], old: list[bool]) -> bool:
    """"I skipped the gala", "علي غاب أمس", "remove Ali" -- never "Ali skipped
    lunch"."""
    if any(_denial(w) for w in words):
        return False
    for i, word in enumerate(words):
        if (_is(word, _CALLED_OFF) or _is(word, _DELETE)) and any(old[i + 1:i + 4]):
            return True
        if _is(word, _CALLED_OFF) and any(old[max(0, i - 3):i]) and all(w in _AFTER_ALL for w in words[i + 1:]):
            return True
    return False


def _there(word: str) -> bool:
    return _is(word, _THERE) or bool(_THERE_AR.match(word))


#: "Should be Perth": what is said to be the right one, right before it.
_SHOULD_BE_EN = re.compile(r"\b(?:should|supposed to|meant to|ought to)(?: have)? (?:be|been|say|read)(?: the| a| an| my)?$")
_SHOULD_BE_AR = re.compile(r"(?:^| )(?:المفروض|المقصود|الصح|والصح|الاصح)(?: (?:تكون|يكون|اكتب|اقول|هي|هو))?$")
#: "Let me correct that", "كتبتها بالغلط": the speaker's own slip.
_SLIP = re.compile(r"\blet me (?:correct|fix) (?:that|this|it|myself)\b"
                   r"|\bi (?:typed|wrote|put|said) (?:\w+ ){0,3}(?:wrong|by mistake|by accident)\b"
                   r"|(?<!\w)(?:خلني|خليني|دعني) اصحح(?!\w)|(?<!\w)(?:كتبت|قلت|حطيت|ذكرت)(?:ه|ها)? بالغلط(?!\w)")


def puts_in_its_place(user_text: str, value: str, new: str) -> bool:
    """Whether a message that names both says *new* is what should stand, or
    that naming *value* was a slip: "I put Adelaide, should be Perth",
    "جورجيا كتبتها بالغلط" -- never "Omar is supposed to be there"."""
    _own, clauses = _of_a_message(user_text or "", value, new)
    if not any(any(c.old) for c in clauses) or not any(any(c.new) for c in clauses):
        return False
    for clause in clauses:
        if any(clause.new):
            before = " ".join(clause.words[:clause.new.index(True)])
            if _SHOULD_BE_EN.search(before) or (_SHOULD_BE_AR.search(before) and clause.new[-1]):
                return True
    return bool(_SLIP.search(" ".join(w for c in clauses for w in c.words)))
