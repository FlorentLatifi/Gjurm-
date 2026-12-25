"""The keyword rules' topic of an article (ADR-046), used when no model has analysed it.

Three kinds of evidence, added up per topic:

* **The outlet's own section**, from the address (``/sport/futboll/…``) or the feed's categories.
  An editor chose it, so it counts most; sections that say nothing ("Aktuale") are ignored.
* **Telling words**: ``STRONG`` stems name the topic by themselves ("aktakuz", "reshje"), ``WEAK``
  ones only point to it ("polici", "ministr"). A word in the headline counts double. Each stem
  counts once, however often it occurs.
* **Two words together** (``PAIRS``): "Serbi" is world news, with "Kosov" it is the dialogue.

When the evidence is thin or two topics are level, the answer is None. A reader is better served
by no topic than by a guess: a wrong one puts the article on the wrong page.

Stems are written folded (ë → e, ç → c, lower case) and match the start of a word; "$" ends the
word. After a change, raise ``RULES_VERSION`` and compare the scores of
tests/unit/test_topic_rules.py before and after (docs/AI_ENRICHMENT.md, "Free mode").
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from urllib.parse import unquote, urlsplit

from gjurme.ingestion.normalize import fold

RULES_VERSION = "2026-12-25"  # part of the key under which the rules' answers are stored

STRONG_WORD, WEAK_WORD = 3, 1
HEADLINE = 2  # a word there counts this many times
EXCERPT_MAX = 5  # all the excerpt's words together, per topic: it mentions much in passing
# Nearly every excerpt names a politician, a country or "the media": that alone says little.
EXCERPT_MAX_PASSING = 2
CATEGORIES_MAX = 6  # the words of the feed's free tags together, per topic
MIN_SCORE = 4  # more than one weak word in the headline, or one strong one in the excerpt
SECONDARY_SCORE = 6  # a strong word in the headline: further topics must be as sure

STRONG: dict[str, str] = {
    "kosovo_serbia": """
        zubin potok|zvecan|leposavi|banjsk|radoici|lista serbe|listes serbe|listen serbe
        |asociacion|veriu i kosov|veriun e kosov|veriut te kosov|mitrovices se veriut
        |mitrovicen e veriut|mitrovica e veriut|lugina e preshev|lugines se preshev|petkoviq
        |dialogut me serbi|dialogu me serbi|kosove-serbi|kosove - serbi""",
    "elections": """
        zgjedhj|zgjedhor|votues|kqz$|kqz-|kutit e votimit|kutive te votimit|numerimi i vot
        |fletevotim|exit poll|sondazh|election""",
    "eu_integration": """
        anetaresimi ne be|anetaresimin ne be|bashkimi evropian|bashkimit evropian
        |bashkimi europian|bashkimit europian|bashkimin evropian|schengen|vizat$|vizave
        |komisioni evropian|komisionit evropian|marta kos|integrimi ne be|integrimin ne be
        |integrimit evropian|integrimit europian|integrimi europian|integrimi evropian
        |kapitujt|kapitujve|raporti i progresit|perafrimit me be|perafrim me be
        |status kandidat|statusin kandidat|statusi kandidat|statusin e kandidatit
        |statusit te kandidatit|plani i rritjes|planit te rritjes|planin e rritjes
        |agjenda e reformave|agjendes se reformave|agjenden e reformave|drejt nato
        |anetaresimi ne nato|anetaresimin ne nato|anetaresimit ne nato|fondet e be|liberalizim""",
    "crime_justice": """
        arrest|gjykat|prokuror|aktakuz|aktgjykim|gjyq|vras|vrit|vrau|korrupsion|denohe|denua
        |denim|vjedh|vidh|grabit|drog|kokain|marihuan|heroin|kanabis|narkotik|burg$|burgu
        |paraburg|krim$|krime$|krimin|krimet|krimi$|fajesi|mashtrim|mashtroi|mashtrues|spak$
        |spak-|gjkko|konfisk|flagranc|atentat|trafikim|trafikant|perdhun|pedofil|femicid
        |ekstrad|falsifik|kontraband|specialja|dhomat e specializ|hetuesi|hetimin penal
        |i dyshuari|te dyshuarit|te pandehur|te akuzuar|i akuzuar|fajde|pastrim parash
        |shperdorim|deshmitar|avokat|apeli|murder|police arrest|court$|sekuestr|te dyshuarin
        |specialen|speciales|specialeve|prang|ryshfet|vret$|therje|autopsi|rigjykim|verdikt
        |haraç""",
    "security_defense": """
        kfor|ushtri|ushtar$|ushtaret|ushtareve|fsk$|fsk-|forcat e armatosura
        |forcave te armatosura|ministri i mbrojtjes|ministria e mbrojtjes
        |ministrin e mbrojtjes|ministrise se mbrojtjes|terroriz|himars|dron$|dronet|droneve
        |manovr|municion|sistemet raketore""",
    "accidents_disasters": """
        aksident|zjarr$|zjarri$|zjarret|zjarrit|zjarrfik|vershim|permbytj|termet|shperthimi
        |shperthim$|fatkeqesi|humb jeten|humbi jeten|humbin jeten|humben jeten|rrezimi i nje
        |rrezimi i heli|rrezohet nje heli|helikopter|lavin|flaket|flaken|perfshihet nga flak
        |rreshqitj|crash|wildfire|earthquake|ortek|orteq|permbysj|veture e djeg""",
    "health": """
        shendet|spital|mjek|semund|vaksin|pacient|farmac|ilac|kancer|onkolog|qkuk|shskuk
        |avastin|klinik|barna$|barnat|barnave|infeksion|simptom|vitamin|diabet|fruth|autiz
        |transplant|shtatzan|veshka|covid|gripi$|gripit|kirurg|diagnoz|kolesterol|epidemi
        |tension i gjakut|tensionit te gjakut|insult$|insulti$|insultit|infarkt|sulm ne zemer
        |ibuprofen|eutanazi|health|doctor|disease|blood pressure|vaccine|medical|cancer|kidney
        |shtatzen|farmak|dhimbje|ilaç|pain$|patients""",
    "education": """
        shkoll|universitet|student|arsim|nxenes|mesues|mesimdhen|provim|matura$|matures|rektor
        |fakultet|school|university|bursa studimi|bursa per student|bursat per student""",
    "sports": """
        futboll|ndeshj|kampion|champions|gol$|gola$|golat|golin|gole$|golash|het-trik|hat-trik
        |sport|olimpi|trajner|stervit|lojtar|superlig|bundeslig|la liga|premier league
        |seria a$|serie a$|serie a/|seria a/|conference|europa league|liga e|ligen e|liges se
        |basket|volejboll|hendboll|tenis$|tenisti|boksi$|boksier|atlet|transferim|merkat|uefa
        |fifa|ffk$|ffk-|fshf|fiba|nba|formula 1|grand prix|stadium|penallti|derbi|skuadr
        |kombetarja|kombetares|kombetaren|playoff|play-off|play off|topi i arte|liverpool
        |real madrid|barcelon|bayern|juventus|arsenal|chelsea|manchester|tottenham|dortmund
        |guardiola|napoli$|lazio$|lazios|milan$|milani$|milanin|milanit|interi$|interit
        |interin|psg|ajax|besiktas|galatasaray|fenerbah|vllaznia|egnatia|flamurtari|fc drita
        |fc ballkani|fc prishtina|kikboks|boks$|lojerat mesdhetare|lojerave mesdhetare|ronaldo
        |messi$|mbappe|yamal|bellingham|nokaut|medalj|football|knockout|coach|man utd|carabao
        |knicks|lakers|kupa e|kupen e|kupes se|lojerat olimp|turneu|skuader|gjysmefinal
        |cerekfinal|finalen e|finalja e|hat-tric|het-tric""",
    "culture_entertainment": """
        film|muzik|koncert|festival|kenge$|kenga|kengen|kenget|artist|aktor|teat|shfaqje|album
        |libri$|librin|librit|librat|romani$|romanin|ekspozit|piktor|piktur|letersi|poet$
        |poezi|poeti|big brother|bbvk|babadim|reality|showbiz|kinema|netflix|koreograf
        |skenograf|oskar|grammy|celebrit|bukuroshe|videoklip|muze$|muzeu|trashegimi|arkeolog
        |horoskop|eurovizion|eurovision|karikatur|fustan|dizajner|regjisor|dokumentar|singer
        |movie|evrovizion|oscar|kardashian|taylor swift|jennifer lopez|kate middleton|balad""",
    "environment_energy": """
        energji|energjetik|rryme$|rrymen|rryma$|rrymes|kostt|kek$|kek-|termocentral|termokos
        |qymyr|ngrohj|hidrocentral|panele diell|solar|ndotj|mjedis|klimatik|klimes|klima$
        |temperatur|reshje|bore$|bora$|bores$|stuhi|thatesir|moti$|motit$|vranesir|riciklim
        |pyjet|pyjeve|biodiversit|ndryshimet klimatike|vale te nxehte|energy|climate|weather
        |met office""",
    "infrastructure_transport": """
        autostrad|asfalt|hekurud|treni$|trenat|trenave|infrakos|aeroport|bajpas|rruges se
        |segmentin rrug|segmenti rrug|rruga rajonale|rruges rajonale|rrugor|leje ndertimi
        |leje per ndertimin|ujesjelles|kanalizim|ndricimit publik|patentave|patente shoferi
        |punimet ne|ura e re|ures se re|urbanistik|pikat kufitare|piken kufitare
        |pikave kufitare|kolonat|kolona te gjata|unaza e|unazes se|parkim""",
    "diaspora": """
        diaspor|mergat|emigrant|emigracion|migrant|refugjat|azilkerk|kurbet|bashkatdhetar
        |konsullat|trafik emigrant|debimi i emigr""",
    "technology_science": """
        teknologji|internet|aplikacion|inteligjenca artificiale|inteligjences artificiale
        |inteligjencen artificiale|chatgpt|openai|nvidia|google|iphone|samsung|youtube
        |whatsapp|softuer|haker|kiberneti|satelit|nasa|robot|kompjuter|smartphone|algoritm
        |startup|shkencetar|fortnite|videoloj|artificial intelligence|technology|scientist
        |microsoft|spacex|kuantik|meteor|asteroid|kozmik|galakt|laborator|starlink|eksperiment
        |moon$|earth""",
    "economy": """
        ekonomi|cmimet|cmimeve|inflacion|buxhet|tatim|taksa|invest|biznes|eksport|import
        |banka qendrore|bankes qendrore|bankat|bankave|bankes komb|guvernator|tender|pagat$
        |pagave|paga minimale|page$|dogan|tregti|kredi|bujqesi|bujqesor|fermer|ipard|turiz
        |prokurim|sindikat|privatiz|punesim|papunesi|inflation|borsa|trepc|grev|economy
        |market$|cmimi i naft|nafta sot|nafta bie|bursat nderkomb|bursave|bitcoin|kartemonedh
        |euroja digjitale|euros digjitale|norma baze|normen baze|normat e interesit
        |normave te interesit|norma e interesit|normen kryesore te interesit|bonus|punedhen""",
    "international": """
        shba$|shba-|sh.b.a|rusi$|rusia|rusise|rusine|ruse$|rus$|ruset$|ukrain|trump|putin
        |zelensk|netanyah|netanja|izrael|irani$|iranit|iran$|iranin|iraniane|gaza$|gazes|hamas
        |kina$|kines$|kinen|kineze|xi jinping|okb$|okb-|g20|erdogan|macron|merz$|meloni
        |starmer|orban|kreml|moska|moske|kiev|siri$|sirise|liban|sudan|somali|venezuel|taleban
        |afgan|hormuz|armepushim|pentagon|shtepia e bardhe|shtepise se bardhe|palestin|rubio
        |india$|indise|pakistan|japoni|kore|brazil|eisenkot|israel|russia""",
    "society": """
        te drejtat e njeriut|te drejtave te njeriut|barazi gjinore|barazise gjinore
        |dhuna me baze|dhunes me baze|dhune ne familje|dhuna ne familje|kisha$|kishes|xhami
        |papa fran|papa leo|papes$|besimtar|myslim|katolik|ortodoks|lgbt|varferi
        |ndihma sociale|ndihmes sociale|skema sociale|kodi civil|kodit civil|kodin civil
        |gazetaret|gazetareve|agk$|agk-se|lirine e medias|liria e medias|lirise se medias
        |keqinform|dezinform|pensionist|pensionet|pensioneve|human rights|ipeshkv|mesha$
        |meshen|katedral|dom gjergj|prift|imam|haxh$|shoqerise civile|shoqeria civile
        |shoqerine civile""",
    "politics": """
        kuvend|opozit|deputet|pdk$|pdk-|ldk$|ldk-|lvv|vetevendosj|aak$|aak-|bdi$|bdi-|lsi$
        |nisma$|koalicion|mocion|legjislatur|parlamentar|interpelanc|projektligj
        |komisioni hetimor|komisionit hetimor|qeverise se re|qeveria e re|partia|partise
        |demokratike|socialist|doreheqj|jep dorehe|protest|kryeparlamentar|zevendeskryemin
        |mblidhet qeveria|mbledhje elektronike|mbledhjen e qeveri|mbledhje te qeveri
        |seance plenare|seancen plenare|seanca plenare|kryebashkiak|ligjvenes""",
}

WEAK: dict[str, str] = {
    "kosovo_serbia": """
        serb|vuciq|vucic|beograd|daciq|dialog|veriu$|veriut$|veriun|mitrovic|kamberi""",
    "elections": "votim|votat|votave|kandidat|fushat",
    "eu_integration": """
        be-|bruksel|integrim|anetaresim|kapituj|negociat|nato$|nato-|evropian|europian""",
    "crime_justice": """
        polici|policor|hetim|hetoh|hetoj|akuz|dyshoh|dyshua|seanc|hages|dhun|therte|thike
        |pistolet|armeve|arme$|viktim|plagos|rrah|kerkim|drejtesi|vdekj|masa e sigur|aksion
        |zhduk|ngacm|kanos|speciale|hage$|haga$|gjob|padi$|padis|denonc|abuz|keqperdor
        |keqtrajt|policve|i mitur|te mitur|kallez""",
    "security_defense": """
        nato$|nato-|mbrojtj|siguri|terror|raket|kufi|ushtarak|arme$|inteligjenc""",
    "accidents_disasters": """
        vdes|vdiq|vdekur|plagos|perplas|pa jete|te pajete|i pajete|automjet|makina$|viktima$
        |zjarr|mbyt|shperthe|rrezoh|rrezim|flak|djeg""",
    "health": """
        trajtim|zemr|gjum|stres|diet|ushqime|grip|operacion|sheru|plak|virus|sleep|heart|teeth
        |mushkeri|foshnj|lindj|imunitet""",
    "education": "mesim|kurrikul|akademi|teste|teacher",
    "sports": """
        fitore|fiton|mposht|loje$|lojes$|barazim|sezon|botero|liga$|ligat$|klub|ekip|top$
        |kupa$|kupen|asllani|rekord|kontrat|dyluftim|gym$|karrier|united$|unitedi|duel|ring$
        |ringun|finale""",
    "culture_entertainment": """
        cift|dashuri|martes|dasm|modele|moda$|skene$|skenen|foto$|emision|kultur|cmimin|cmimi$
        |banoret|bukuri|vip$|lifestyle|people who|princ harry|princi|mbret|atraksion|pushime
        |emocion""",
    "environment_energy": """
        reduktim|elektrik|gaz$|gazit|mbetje|natyr|diell|shi$|shiu$|lumi|dimer|dimri""",
    "infrastructure_transport": """
        rrug|ndertim|ndertoh|trafik|transport|autobus|shofer|qarkullim|vozit|bashkia e|ura$
        |ures$|port$|punime|makina$|driving|aeroplan|udhetar|flutur|vetur""",
    "diaspora": "azil|emigr|migrim|zvicer|shqiptaret ne|debuar|pa letra|bashkatdhet|merg",
    "technology_science": """
        shkenc|studim|digjital|telefon|instagram|tiktok|kibern|study|musk|planet|qiell""",
    "economy": """
        cmim|euro$|eurove|milion|miliard|dollar|leke$|lekesh|borxh|banka$|kompani|fatur|tarif
        |pronat|prona$|pages|pension|punetor|tregu|tregj|shitj|monedh|naft|karburant|turist
        |konkurrenc|miniere|minator|interesit|sektori privat|lehon""",
    "international": """
        ambasador|diplomat|samit|gjerman|franc|britani|itali|turqi|kroaci|kroat|greqi|greke
        |amerikan|evrope$|evropa$|europa$|europe$|botes|konflikt|luft|ushtarak|serbi$|serbia
        |serbise|serbine|kanada|spanj|austri|zvicer|president|kube|kuba$|bolivi|kuvajt|hungari
        |mbreteria e bashkuar|global""",
    "society": """
        gjinor|grave$|grate|femij|festa|krishtlindj|fund vit|vjetor|media|gazetar|qytetar
        |tradit|fetar|familj|pretend|rreme|rrejshem|solidar|bamires|humanitar|jetim|varfer""",
    "politics": """
        qeveri|ministr|kryeministr|president|parti$|kryetar|bashki|komun|politik|ligj
        |parlament|kurti$|kurtit|kurtin|rama$|rames|ramen|berish|haradinaj|osmani|haxhiu
        |basha$|veliaj|konjufc|gervalla|svecl|mickoski|kasami|thaci|hoti$|shiroka|abazi|vv$
        |vv-|ps$|pd$|ps-|pd-|debat|shkark|emeroh|pergjigj|reagon|akuzon|kritik|institucion""",
}

_WAR = ("dron", "raket", "sulm", "vrit", "vras", "ushtar", "bombard")
_AT_WAR = ("ukrain", "kiev", "rus", "izrael", "gaza", "iran", "liban", "sirise")

# One stem in the headline and the other there or in the excerpt: as much as a strong word.
PAIRS: tuple[tuple[str, str, str], ...] = (
    ("serb", "kosov", "kosovo_serbia"),
    ("vuciq", "kosov", "kosovo_serbia"),
    ("dialog", "kosov", "kosovo_serbia"),
    ("dialog", "serbi", "kosovo_serbia"),
    ("polici", "kapen", "crime_justice"),
    ("polici", "ndaloh", "crime_justice"),
    ("hage", "ish-krer", "crime_justice"),
    ("hage", "uck", "crime_justice"),
    ("hage", "thaci", "crime_justice"),
    ("makin", "perplas", "accidents_disasters"),
    ("automjet", "perplas", "accidents_disasters"),
    ("kompani", "milion", "economy"),
    ("aksident", "autostrad", "accidents_disasters"),
    ("aksident", "rrug", "accidents_disasters"),
    ("dhun", "protest", "politics"),
    ("cmim", "gazetar", "society"),
    ("fiton", "cmimin", "culture_entertainment"),
    ("fitues", "cmimi", "culture_entertainment"),
    *((war, where, "international") for war in _WAR for where in _AT_WAR),
)

# Acronyms that are ordinary words in lower case ("be", "ai" = "he"): matched as written.
_ACRONYMS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("eu_integration", re.compile(r"\bBE(?:-[a-zë]+)?\b")),
    ("technology_science", re.compile(r"\b(?:AI|IA)(?:-[a-zë]+)?\b")),
)

# "The Kosovo Liberation Army" is in every report about the trials in The Hague.
_NOISE = re.compile(r"ushtri\w* clirimtare")

# An outlet's section or category, folded and with single spaces: (topic, how sure). An editor's
# "Sport" is certain; "Bota" and "Kronika" hold a little of everything.
_SECTIONS: tuple[tuple[str, int, str], ...] = (
    ("sports", 12, "sport|sports|sporti|sporte te tjera|futboll|futbolli|football|tenis"),
    ("sports", 12, "basketboll|transferimet|superliga|premier league|serie a|la liga"),
    ("economy", 6, "ekonomi|ekonomia|biznes|business|economy|financa"),
    ("health", 7, "shendetesi|shendetesia|shendeti|shendet|health|mjekesi"),
    ("technology_science", 6, "teknologji|teknologjia|tech|technology|inovacion"),
    ("technology_science", 4, "science tech|auto amp tech|auto tech|shkence|shkenca|tekno"),
    ("culture_entertainment", 7, "showbiz|argetim|muzike|film|magazine|bota e yjeve"),
    ("culture_entertainment", 6, "kulture|kultura|culture|art|arte|libra"),
    ("culture_entertainment", 4, "lifestyle|life style|stili i jetes|horoskopi"),
    ("education", 7, "arsim|arsimi|education"),
    ("environment_energy", 6, "mjedis|mjedisi|ambient|moti|energji|energjia|energjetike"),
    ("crime_justice", 5, "kronike|kronika|kronike e zeze|kronika e zeze|krim|drejtesi|drejtesia"),
    ("international", 5, "bota|bote|globi|world|nderkombetare|ballkani|lufta ne ukraine"),
    ("politics", 4, "politike|politika|politics"),
    ("diaspora", 6, "diaspora|diaspore|mergata"),
    ("society", 4, "sociale|shoqeri|shoqeria|society"),
    ("elections", 6, "zgjedhje|zgjedhjet|zgjedhjet lokale"),
    ("security_defense", 4, "siguri|siguria|mbrojtje|mbrojtja"),
)
SECTIONS = {name: (topic, sure) for topic, sure, names in _SECTIONS for name in names.split("|")}
# Sections with a second word: "Futboll Bota", "Sport Shqipëri".
_SPORT_SECTION = re.compile(r"(?:sport|futboll)\b")


def _stems(text: str) -> re.Pattern[str]:
    parts = [
        re.escape(p[:-1]) + r"(?![0-9a-z])" if p.endswith("$") else re.escape(p)
        for p in (" ".join(fold(s).split()) for s in text.split("|"))
        if p
    ]
    # the longest first, so that "ministri i mbrojtjes" is not found as "ministr"
    return re.compile(r"(?<![0-9a-z])(" + "|".join(sorted(parts, key=len, reverse=True)) + ")")


_PATTERNS = [
    (topic, weight, _stems(stems))
    for lists, weight in ((STRONG, STRONG_WORD), (WEAK, WEAK_WORD))
    for topic, stems in lists.items()
]
_PASSING = {"politics", "society", "international"}
# A tie goes to the more telling topic: nearly every report has a politician or a country in it.
_ORDER = {topic: i for i, topic in enumerate(STRONG)}


def _text(raw: str | None) -> str:
    return _NOISE.sub("", " ".join(fold(raw or "").split()))


def section_topics(url: str | None, categories: Iterable[str] = ()) -> dict[str, int]:
    """What the outlet's own section and categories say: topic → points."""
    path = unquote(urlsplit(url or "").path)
    found: dict[str, int] = {}
    for raw in (*path.split("/")[1:-1], *categories):
        name = re.sub(r"[^a-z0-9]+", " ", fold(raw)).strip()
        topic, sure = SECTIONS.get(name, ("", 0))
        if not topic and _SPORT_SECTION.match(name):
            topic, sure = SECTIONS["sport"]
        if topic and sure > found.get(topic, 0):
            found[topic] = sure
    return found


def topic_scores(
    title: str, excerpt: str | None = None, url: str | None = None, categories: Iterable[str] = ()
) -> Mapping[str, int]:
    """Points per topic, for :func:`topics_of` and for explaining a result."""
    categories = list(categories)
    head, body, tags = _text(title), _text(excerpt), " | ".join(_text(c) for c in categories)
    sections = section_topics(url, categories)
    scores: dict[str, int] = defaultdict(int, sections)
    in_excerpt: dict[str, int] = defaultdict(int)
    in_tags: dict[str, int] = defaultdict(int)
    for topic, weight, pattern in _PATTERNS:
        in_head = set(pattern.findall(head))
        scores[topic] += len(in_head) * weight * HEADLINE
        in_excerpt[topic] += len(set(pattern.findall(body)) - in_head) * weight
        in_tags[topic] += len(set(pattern.findall(tags)) - in_head) * weight
    for topic, pattern in _ACRONYMS:
        if pattern.search(title):
            scores[topic] += STRONG_WORD * HEADLINE - 1
    start, anywhere = f" {head}", f" {head} {body}"
    paired = {
        topic
        for a, b, topic in PAIRS
        if (f" {a}" in start and f" {b}" in anywhere) or (f" {b}" in start and f" {a}" in anywhere)
    }
    for topic in paired:
        scores[topic] += STRONG_WORD * HEADLINE
    for topic, points in in_excerpt.items():
        scores[topic] += min(points, EXCERPT_MAX_PASSING if topic in _PASSING else EXCERPT_MAX)
    for topic, points in in_tags.items():
        if topic not in sections:  # already counted as the section
            scores[topic] += min(points, CATEGORIES_MAX)
    return {topic: points for topic, points in scores.items() if points}


def topics_of(
    title: str, excerpt: str | None = None, url: str | None = None, categories: Iterable[str] = ()
) -> tuple[str | None, list[str]]:
    """The main topic, None when the evidence is thin, and at most two further ones."""
    scores = topic_scores(title, excerpt, url, categories)
    ranked = sorted(scores, key=lambda t: (-scores[t], _ORDER[t]))
    if not ranked or scores[ranked[0]] < MIN_SCORE:
        return None, []
    return ranked[0], [t for t in ranked[1:] if scores[t] >= SECONDARY_SCORE][:2]
