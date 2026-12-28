"""What the app decides and checks in a research without asking a model."""

import pytest

from harnass.engine import research_checks as checks

WEB = [
    "What is the latest version of Python?",
    "What is the price of an RTX 4060?",
    "Who is the president of France?",
    "How many people live in India today?",
    "What is the population of Japan?",
    "Is it legal to fly a drone in Germany?",
    "What does the new tax law change?",
    "What is the world record in the 100 m?",
    "How many countries are there in Africa?",
    "Which phones came out in 2025?",
    "What happened in the news this week?",
    "When was the iPhone 6 announced?",
    "How much RAM does the MacBook Air come with?",
    "When was Google founded?",
    "Does Ubuntu 24.04 use Wayland?",
    "What is the current exchange rate of the euro?",
    "When was the last release of Django?",
    "How old is Tom Hanks?",
    "What did Acme Corp earn, in how many dollars?",
    "What are the newest findings about sleep?",
    "What changed in Qwen3 since its first date of release?",
    "How much does a flight to New York cost?",
]
NEVER = [
    "What is 17 * 23?",
    "Calculate 15% of 240",
    "what is the square root of 144",
    "(3 + 4) * 2 - 1",
    "Translate 'good morning' into French",
    "Please translate this sentence: the price is high",
    "How do you say thank you in Japanese?",
    "Rewrite this paragraph in simpler words",
    "Proofread the following text",
    "Correct the grammar in this sentence: he go home",
    "What do you think of my poem about the news?",
    "Is this any good? It is my essay.",
    "Summarize the following text",
]
NEITHER = [
    "What is the capital of Australia?",
    "List or tuple in Python: when do I use which?",
    "When should I use a dict in Python",
    "Why is the sky blue?",
    "How does a vaccine work?",
    "What is Ohm's law?",
    "What is Newton's second law of motion?",
    "Who painted the Mona Lisa?",
    "In which year did World War II end?",
    "What is the difference between weather and climate?",
    "How does an electric current flow in a wire?",
    "What is photosynthesis?",
    "Why did the Roman Empire fall?",
    "What is the speed of light?",
    "How do I boil an egg?",
    "What is known about black holes?",
]


@pytest.mark.parametrize(
    ("question", "way"),
    [(q, "web") for q in WEB] + [(q, "never") for q in NEVER] + [(q, "") for q in NEITHER],
)
def test_rules_for_the_web(question: str, way: str) -> None:
    assert checks.web_rule(question) == way


AGREE = [
    ("What is the capital of Australia?", "Canberra", "The capital is Canberra.", "It is Canberra."),
    ("Who painted the Mona Lisa?", "Leonardo da Vinci", "Leonardo da Vinci painted it.", "da Vinci"),
    ("In which year did World War II end?", "1945", "It ended in 1945.", "In September 1945."),
    ("How many legs has a spider?", "Eight", "A spider has 8 legs.", "8 legs"),
    ("What is the boiling point of water?", "100 degrees Celsius", "100 degrees C", "It is 100 degrees Celsius."),
    ("Is the Moon a planet?", "No, it is a moon.", "No, not a planet.", "No, it is not a planet."),
    ("How fast is light?", "About 300,000 km per second", "300000 km/s", "300,000 kilometres each second"),
    ("What gas do plants take in?", "Carbon dioxide", "Plants take in carbon dioxide.", "Carbon dioxide (CO2)"[:14]),
    ("What is the largest planet?", "Jupiter", "Jupiter.", "The largest planet is Jupiter."),
    ("What does HTTP stand for?", "HyperText Transfer Protocol", "Hypertext Transfer Protocol.", "Hypertext transfer protocol"),
    ("Who wrote Hamlet?", "William Shakespeare", "Shakespeare wrote Hamlet.", "William Shakespeare."),
]
DISAGREE = [
    ("What is the capital of Australia?", "Canberra", "Sydney", "Canberra"),
    ("What is the capital of Australia?", "The capital is Canberra.", "The capital is Sydney.", "The capital is Canberra."),
    ("Who painted the Mona Lisa?", "Leonardo da Vinci", "Michelangelo", "Leonardo da Vinci"),
    ("In which year did World War II end?", "1945", "1944", "1945"),
    ("How many legs has a spider?", "8", "6", "8"),
    ("How fast is light?", "300,000 km per second", "186,000 miles per second", "300,000 km per second"),
    ("Is Pluto a planet?", "Yes", "No", "No"),
    ("Is Pluto a planet?", "Pluto is a planet.", "Pluto is not a planet.", "Pluto is not a planet."),
    ("Who was the first US president?", "George Washington", "George Bush", "George Washington"),
    ("When was the city founded?", "In 1850", "It was founded long ago.", "1850"),
    ("What is the tallest mountain?", "Mount Everest", "K2", "Mount Everest"),
    ("What is the largest ocean?", "The Pacific", "The Atlantic", "The Pacific"),
    ("Who invented the telephone?", "I don't know", "I don't know", "I don't know"),
    ("Who invented the telephone?", "Alexander Graham Bell", "Not sure, maybe Bell", "Alexander Graham Bell"),
    ("What is the currency of Japan?", "", "Yen", "Yen"),
    ("How tall is the tower?", "330 metres", "300 metres", "324 metres"),
    ("How fast is light?", "300000", "300,000 km", "300,000 miles"),
    ("What colour is the ruby?", "Red", "Red or pink, often", "Blue"),
]


@pytest.mark.parametrize(("question", "a", "b", "c"), AGREE)
def test_answers_that_agree(question: str, a: str, b: str, c: str) -> None:
    assert checks.agree(a, b, c, question)


@pytest.mark.parametrize(("question", "a", "b", "c"), DISAGREE)
def test_answers_that_differ(question: str, a: str, b: str, c: str) -> None:
    assert not checks.agree(a, b, c, question)


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("1,000 people", "1000 people"),
        ("one thousand people", "1000 people"),
        ("5% of all", "5 percent of all"),
        ("twenty-five years", "25 years"),
        ("a million", "1,000,000"),
        ("1.5 billion", "1,500,000,000"),
        ("one hundred and five", "105"),
        ("on 2020-03-12", "on 12 March 2020"),
        ("on 12.03.2020", "March 12, 2020"),
        ("from 1914–1918", "1914 and 1918"),
        ("it is 3.0 m", "it is 3 m"),
        ("12 lakh", "1,200,000"),
    ],
)
def test_numbers_written_in_other_ways_are_the_same(one: str, other: str) -> None:
    assert checks.numbers(one) == checks.numbers(other)


def test_numbers_that_are_not_meant_as_one() -> None:
    assert checks.numbers("one of the moons, and millions of years") == set()
    assert checks.numbers("version 3.13.1 of 5% and 5") == {"3.13.1", "5%", "5"}


PAGE = (
    "The Eiffel Tower is a wrought-iron lattice tower in Paris. It is “330 metres” (1,083 ft) tall,\n"
    "and it was completed in 1889. It was not meant to stay."
)


@pytest.mark.parametrize(
    "quote",
    [
        "It is 330 metres (1,083 ft) tall",
        'it IS "330 metres"  (1083 ft) tall',
        "is a wrought iron lattice tower in Paris",
        "tower is a wrought-iron lattice tower in the Paris. It is 330 metres (1,083 ft) tall",  # one word too many
    ],
)
def test_a_quote_is_found_and_replaced_by_the_real_words(quote: str) -> None:
    found = checks.quote_in(PAGE, quote)
    assert found and " ".join(found.split()) in " ".join(PAGE.split())


@pytest.mark.parametrize(
    "quote",
    [
        "330 metres tall",  # too short to prove anything
        "It is 300 metres (1,083 ft) tall, and it was completed in 1889.",  # a changed number
        "It was meant to stay.",  # a lost "not"
        "The tower is the most visited monument in the world",
    ],
)
def test_a_wrong_quote_is_refused(quote: str) -> None:
    assert checks.quote_in(PAGE, quote) is None


@pytest.mark.parametrize(
    ("fact", "problem"),
    [
        ("The Eiffel Tower is 330 metres tall.", ""),
        ("It was completed in 1889.", ""),
        ("The tower is 300 metres tall.", "number"),
        ("Gustave Eiffel built the tower, which is 330 metres tall.", "name"),
        ("London has a tower that is 330 metres tall.", "name"),
        ("The tower was meant to stay.", ""),  # only the quote can tell, see below
        ("They love climbing this famous monument every summer.", "more"),
    ],
)
def test_a_fact_has_to_stand_in_its_passage(fact: str, problem: str) -> None:
    quote = "it was completed in 1889" if "1889" in fact else "It is 330 metres tall"
    got = checks.fact_problem(fact, quote, PAGE)
    assert (problem in got) if problem else not got


def test_a_fact_may_not_take_another_number_of_its_passage() -> None:
    page = "It is 330 metres tall, about the same height as an 81-storey building."
    assert "quote" in checks.fact_problem("The tower is 81 metres tall.", "It is 330 metres tall", page)


def test_a_fact_may_not_turn_its_quote_around() -> None:
    assert "opposite" in checks.fact_problem("The tower was meant to stay.", "It was not meant to stay.", PAGE)
    assert "opposite" in checks.fact_problem("The tower is not in Paris.", "tower in Paris", "A tower in Paris.")


def test_sentences_keep_their_marks() -> None:
    text = "- It is 330 m tall. [1]\nIt was done in 1889 [2]. See e.g. Paris. And Dr. Who agrees."
    assert checks.sentences(text) == [
        "It is 330 m tall. [1]",
        "It was done in 1889 [2].",
        "See e.g. Paris.",
        "And Dr. Who agrees.",
    ]


def test_links_and_addresses_are_taken_out() -> None:
    assert checks.tidy("**See** [the site](http://evil.example) at www.evil.example [1, 2]") == "See the site at  [1][2]"


def test_search_results_without_shops_videos_and_doubles() -> None:
    urls = [
        "https://www.amazon.de/tower", "https://youtube.com/watch?v=1", "https://blog.example.com/tower",
        "https://www.facebook.com/tower", "https://shop.example.net/search?q=tower",
        "https://example.net/tower.pdf", "/go/v1/x", "https://en.wikipedia.org/wiki/Tower",
        "https://en.wikipedia.org/wiki/Tower_height", "https://www.nps.gov/tower",
    ]  # fmt: skip
    results = [{"href": url, "title": "Eiffel Tower height", "body": ""} for url in urls]
    picked = [url for url, _ in checks.pick_pages(results, "How tall is the Eiffel Tower?", 4)]
    assert picked == [
        "https://en.wikipedia.org/wiki/Tower",
        "https://www.nps.gov/tower",
        "https://blog.example.com/tower",
    ]


def test_passages_are_short_and_the_fitting_ones_are_picked() -> None:
    filler = "Visitors come to see it all year and take many pictures of it. " * 30
    page = f"# Tower\n\n## Visit\n\n{filler}\n\n## Height\n\nThe [tower](x) is **330 metres** tall. It stands in Paris."
    cut = checks.page_passages(page)
    assert all(len(text.split()) <= 150 for _, text in cut) and len(cut) > 2
    [first, *_] = checks.best_passages([cut], "How tall is the tower in metres?")
    assert first == (0, "Height", "The tower is 330 metres tall. It stands in Paris.")
    long = [[("", "tower " * 150)] * 4] * 4
    assert len(checks.best_passages(long, "tower")) == 4
    assert len(checks.best_passages(long, "tower", room=500)) == 2


def test_a_sentence_from_the_model_says_so_before_its_full_stop() -> None:
    from harnass.engine.research_runner import _unchecked

    marked = _unchecked("Water boils at 100 degrees.")
    assert marked == "Water boils at 100 degrees (not checked)."
    assert checks.sentences(f"{marked} It freezes at 0 [1].") == [marked, "It freezes at 0 [1]."]


@pytest.mark.parametrize(
    ("question", "one"),
    [
        ("At what temperature in degrees Celsius does water boil at sea level?", True),
        ("Who wrote the play Romeo and Juliet?", True),
        ("In which month and year was Ubuntu 22.04 released?", True),
        ("how many people live in india", True),
        ("How tall is the Eiffel Tower today, and in which year was it completed?", False),
        ("Who is the prime minister of India and since when?", False),
        ("How does a solar cell work?", False),
        ("What is quantum entanglement?", False),
        ("Is nuclear energy safe?", False),
        ("Compare Mercury and Venus.", False),
        ("best laptop for students", False),
    ],
)
def test_a_question_for_one_thing_is_told_from_the_others(question: str, one: bool) -> None:
    assert checks.asks_for_one(question) is one


def test_a_fact_speaks_of_the_matter_and_not_of_the_page() -> None:
    passage = "The page of the city says that the tower is 330 metres tall."
    quote = "the tower is 330 metres tall"
    assert "about the page" in checks.fact_problem("The passages mention that the tower is 330 metres tall.", quote, passage)
    assert checks.fact_problem("The tower is 330 metres tall.", quote, passage) == ""


ROCKS = "What are the three main types of rock, and how does each one form?"


@pytest.mark.parametrize(
    ("part", "same"),
    [
        ("How does each of the three main types of rock form?", True),
        ("How does each one form?", False),  # it says nothing on its own
        ("How does the first main type of rock form?", False),
        ("How does igneous rock from Hawaii form?", False),
    ],
)
def test_a_part_stands_alone_and_adds_nothing(part: str, same: bool) -> None:
    assert checks.asks_the_same("how does each one form", part, ROCKS) is same


def test_a_fact_has_to_do_with_the_question() -> None:
    web = "In which year did he propose it? (Who invented the World Wide Web)"
    assert checks.on_the_subject("He proposed the World Wide Web in 1989.", "proposal for the World Wide Web", web)
    assert not checks.on_the_subject("The Rubik's cube was invented in 1974.", "Rubik's cube invented in 1974", web)
    form = "How does each one form? (What are the three main types of rock)"
    assert checks.on_the_subject("Igneous rock forms when magma cools.", "magma cools", form)
    assert not checks.on_the_subject("Protoplanets reach the mass of Mars.", "reach the mass of Mars", form)


def test_who_invented_something_is_no_search_for_ideas() -> None:
    assert checks.aim_rule("Who invented the World Wide Web?") == "find"
    assert checks.aim_rule("Help me invent a new game for two people") == "discover"


FASTAPI = "How do I detect in FastAPI that the client disconnected during a streaming response?"


@pytest.mark.parametrize(("part", "question", "kept"), [
    ("What event says that the client has gone?", FASTAPI, "What event says that the client has gone (FastAPI)?"),
    ("Which method does FastAPI have for it?", FASTAPI, "Which method does FastAPI have for it?"),
    ("How is memory saved?", "How to fix CUDA out of memory with LoRA?", "How is memory saved (CUDA, LoRA)?"),
    ("What do they cost?", "How do heat pumps work, and what do they cost in Germany?", "What do they cost (Germany)?"),
    # A person who only did something is not what a question is about
    ("What could be treated then?", "How did the discovery of penicillin by Alexander Fleming change medicine?", "What could be treated then?"),
    ("How do I sort a list?", "how do i sort a list of names", "How do I sort a list?"),
])  # fmt: skip
def test_a_part_says_what_the_question_is_about(part: str, question: str, kept: str) -> None:
    assert checks.with_subject(part, question) == kept


def test_how_to_do_one_thing_is_one_question() -> None:
    for question in (FASTAPI, "how to fix a flat tyre", "Hi, how can I speed up pandas groupby?", "Please, how should we name branches?"):
        assert checks.asks_how_to(question), question
    for question in ("How does a heat pump work?", "How do I install it, and what does it cost?", "Who built it?", "How many are there?"):
        assert not checks.asks_how_to(question), question
