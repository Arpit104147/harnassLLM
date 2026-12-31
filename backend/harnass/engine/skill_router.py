"""Choose the skill that fits a message: no extra model call, no extra tokens, typos allowed.

The app counts which words appear in the example messages of each skill, in
`builtin_skills/examples.txt`, and picks the skill whose messages look most like the new one
(naive Bayes). On top come signs that are not in single words, such as a pasted error, and the
words the user chose for their own skills. `harnassllm eval --tune` shows how well it works.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from itertools import groupby
from operator import itemgetter

from harnass.engine.no_changes import wants_no_changes
from harnass.engine.skills import (
    Examples,
    SkillDocument,
    builtin_skills,
    example_messages,
)
from harnass.models import StepRecord


# The group of examples that need no skill
NO_SKILL = "-"

_WORD_RE = re.compile(r"[a-z0-9_]+(?:['./+#-][a-z0-9_]+)*[+#]*|https?://|[?]")
# "docker-compose" and "docker compose" are the same
_HYPHEN_RE = re.compile(r"(?<=[a-z])-(?=[a-z])")
_CODE_BLOCK_RE = re.compile(r"```.*?(?:```|$)", re.DOTALL)
# Pasted output says what went wrong, but its words say nothing about what the user wants
_OUTPUT_LINE_RE = re.compile(
    r"^\s*(?:File \".+\", line \d+|at \S+ ?\(|Traceback \(|\d{4}-\d\d-\d\d[T ]\d\d:|\[?(?:INFO|WARN|DEBUG|ERROR)\]?[: ]|>>> |\$ |npm (?:ERR|error)|\^+$"
    # A line of a settings file
    r"|- [\w.-]+:(?:\s|$)|(?<=\s)[\w.-]+: \S)"
)
_ERROR_RE = re.compile(
    r"Traceback \(most recent|\b[A-Z]\w*(?:Error|Exception)\b|\bpanicked at\b|\bfatal:|\berror\[E\d+\]|\bSIG[A-Z]{3,4}\b"
)
_SETUP_ERROR_RE = re.compile(
    r"ModuleNotFoundError|ImportError|Cannot find module|ERESOLVE|ENOENT|npm (?:ERR|error)|No matching distribution"
    r"|command not found|linker|undefined reference|version `?\S+' not found",
    re.IGNORECASE,
)
_CLAUSE_RE = re.compile(r"[.,;!?:\n](?:\s|$)|\b(?:and|but|so|because|since|while|then)\b")
# "- run: npm test" is a line of a settings file and no task
_LIST_ITEM_RE = re.compile(
    r"^\s*(?:\d+[.)]|[-*])\s+(?![\w-]+:(?:\s|$))\S|(?<=\s)\d[.)]\s+\S", re.MULTILINE
)
_FIRST_ACTION_RE = re.compile(r"[\s\d)*-]*(?:(?:first|finally|afterwards|please|pls|just) )*(\w+)")
# Something in this project, not programming in general
_HERE_RE = re.compile(r"\b(?:the|this|these|our|my|we|it|here)\b|\w+\.\w+|\w+\(\)|\w_\w|/\w")
_IN_GENERAL_RE = re.compile(
    r"^(?:what(?:'?s| is| are)|whats|explain) (?:an? |the (?:difference|syntax|meaning|point) )"
    r"|\bdifference between\b|\bsyntax (?:for|of)\b|\bin general\b|^what does (?:\w+ ){1,3}mean\b"
    r"|\bin (?:python|javascript|typescript|java|rust|go|c\+\+|kotlin|swift|php)\b"
)
_THIS_PROJECT_RE = re.compile(r"\b(?:this|these|those|our|my|we|here)\b|\w+\.\w+|\w+\(\)|\w_\w|/\w")
_ASKING_RE = re.compile(
    r"^(?:what|whats|why|how|where|who|which|when|is|are|does|do|did|was|should|whose|explain(?! (?:it |this |that )?in (?:the|a) ))\b"
)
_POLITE_RE = re.compile(
    r"^(?:(?:hey|hi|ok|okay|so|now|and|also|pls|plz|please|then|next|just|again|bro|bhai)[, ]+)*"
    r"(?:(?:can|could|would|will) (?:you|u) (?:please |pls |plz )?|i (?:want|need)(?: you)? to |lets |let's |help me )?"
)
# Something does not work, whatever it is
_BROKEN_RE = re.compile(
    r"\b(?:errors?|exceptions?|fail(?:s|ed|ing|ures?)?|crash\w*|broken?|breaks|bugs?|buggy|wrong|weird|stuck"
    r"|hang(?:s|ing)?|fr(?:ee|o)z\w*|null|undefined|nan|issues?|problems?|trouble|tim(?:es|ed|ing) ?out"
    r"|reject(?:s|ed|ing)|(?<!memory )(?<!building )(?<!code )(?<!text )(?<!data )(?<!basic )(?<!new )(?<!free )block(?:ed|ing|s(?= (?:the|my|me|it|us|all|every|other|input|requests?|users?)\b))"
    r"|lag(?:s|gy|ging)|slow\w*|leak\w*|missing|invalid|incorrect\w*"
    r"|unexpected\w*|mess(?:ed|ing)? up|struggling|instead of|accidentally|glitch\w*|throw(?:s|ing)"
    r"|not (?:work|show|start|load|updat|match|sav|respond|open|connect)\w*"
    r"|(?:is|are|do|does|did|was|wo|ca|can)n'?t (?!you\b|we\b|i\b)\w+)\b"
)
# "The emails end up in spam", "why does the menu jump when I scroll": people say what happens, and mean that it is wrong
_HAPPENS_RE = re.compile(
    r"^(?:(?:my|the|our|this|these|its|all|some|every|half of|sometimes|now|when|if|after|since|as soon as) (?:[\w'.-]+ ){0,7}?"
    r"|it |they |nothing |everything )"
    r"(?:returns?|shows?|gives?|prints?|says?|looks? (?:like|as|odd|strange|wrong|broken)|comes?|goes|go|ends? up|jumps?|stops?|stays?"
    r"|keeps?|disappears?|vanish\w*|moves?|opens?|closes?|loads?|sends?|saves?|starts?|appears?|arrives?|flickers?|blinks?|turns?"
    r"|changes?|counts?|adds?|deletes?|forgets?|ignores?|skips?|repeats?|overlaps?|falls?|flies|gets?|loses?|resets?|only \w+s)\b"
    r"|^why (?:does|do|is|are|did|has|have) (?:the|my|our|this|it|every|all|some)\b.{1,70}"
    r"\b(?:when|after|if|every time|each time|always|never|sometimes|so|still|only|again|suddenly|all the time)\b"
)
_WISH_RE = re.compile(
    r"\b(?:should|must|needs?|want\w*|please|pls|could|would|can (?:you|we|i)|let|make|how|add|like to|i'?d|where|which|what|does it|explain)\b"
)
# "Use sqlite instead of files" and "stop when the loss does not improve" are orders, and nothing is broken
_ONLY_A_CONDITION_RE = re.compile(r"\binstead of\b|\b(?:when|if|until|while|unless|so that|in case|whenever)\b.*", re.DOTALL)
_TESTS_ARE_FINE_RE = re.compile(r"\btests? (?:are |is |all |still )*(?:green|pass\w*|fine|ok|run)\b.{0,20}\bbut\b")
_SEES_RE = re.compile(
    r"\b(?:detect|recogni[sz]e|classify|predict|identify|estimate|tell apart)\b.{0,60}\b(?:from|in|on|of|by)\b.{0,30}"
    r"\b(?:pictures?|images?|photos?|x ?rays?|scans?|audio|recordings?|speech|voices?|reviews?|tweets?|sensor|data|csv|history|past)\b"
)
# A whole new thing, and not something for one that is there
_NEW_APP_RE = re.compile(
    r"^(?:(?:please|pls|can you|could you|help me(?: to)?|i want(?: you)? to|i need|i want|we need|let'?s) )*"
    r"(?:(?:make|build|create|write|code|program|develop|design|start|set up)(?: me| us)? )?(?:an?|our own|my own) (?:[\w'-]+ ){0,4}?"
    r"(?:portal|platform|app|application|system|shop|store|site|website|service|bot|program|game|software|clone|simulator|website builder)\b"
)
_RESOLVED_RE = re.compile(
    r"\b(?:(?:code|app|fix|it) (?:works|is working) now|finally fixed|already fixed|fixed (?:it|the \w+ (?:error|bug))\.?\s+(?:can|could|would) you (?:verify|check|review))\b"
)
_WRONG_BEHAVIOR_RE = re.compile(
    r"\b(?:keeps (?:showing|returning|appearing|giving|failing|crashing|hanging|freezing)\b"
    r"|appearing twice\b|(?:spinning|running|moving) backwards?\b|dropping \d+%|infinite loop\b"
    r"|why (?:is|are|does|do) .{1,50}\b(?:return|show|giv|print|display|count)\w* (?:\w+ )?(?:duplicates?|twice|nothing|zero|0|the wrong|only)\b"
    r"|state update is getting stuck\b)"
)
_COMMIT_DELIVERABLE_RE = re.compile(
    r"\b(?:commit message|commit msg|changelog|release notes|pr description|pull request text)\b"
)
_CONTAINERIZE_EXISTING_RE = re.compile(
    r"\b(?:containeri[sz]e|dockerfile|docker-compose)\b.*\b(?:my|our|this|existing|the) (?:[\w.-]+ ){0,3}(?:app|api|project|(?:micro ?)?service|server|site)\b"
    r"|\b(?:my|our|this|existing) (?:[\w-]+ ){0,3}(?:app|api|project|(?:micro ?)?service|server|site)\b.*\b(?:containeri[sz]e|dockerfile|docker-compose)\b"
)
_DB_SCHEMA_RE = re.compile(
    r"\b(?:table|column|migration|foreign key|primary key|sql|postgres(?:ql)?|sqlite|mysql)\b"
)
_LEAKED_RE = re.compile(
    r"\b(?:secrets?|api ?keys?|tokens?|passwords?|credentials?)\b.{0,50}\b(?:push\w*|commit\w*|leak\w*|public|hard ?coded|repo|git\w*|plain text|logged|printed)\b"
    r"|\b(?:push\w*|commit\w*|leak\w*|publish\w*)\b.{0,30}\b(?:secrets?|api ?keys?|tokens?|passwords?|credentials?)\b"
)
_SO_MANY_THINGS_RE = re.compile(
    r"\b(?:three|four|five|six|seven|eight|nine|ten|several|a few|many|[3-9]|\d\d) (?:small |little |new |more |other )?"
    r"(?:things|tasks|points|changes|wishes|requests|todos|jobs|bugs|fixes|improvements)\b.{0,30}[:,]"
)
_SQL_WANTED_RE = re.compile(r"^(?:(?:please|pls|can you|give me|write|create|show me|i need) )*(?:me )?(?:the |an? |some )?sql\b")
# A table that people see, not one of a database
_SHOWN_TABLE_RE = re.compile(r"\b(?:pagination|sort(?:ing|able|ed)|filter\w*|sticky|scroll\w*|per page|column width|rows? colou?r|html table)\b")
_IN_THE_DATABASE_RE = re.compile(r"\b(?:in|from|into|of|out of) (?:the|our|my) (?:database|db|\w+ table)\b|\bsql\b")
_CONTRAST_BUG_RE = re.compile(
    r"\b(?:but|however)\b.{0,80}\b(?:fail\w*|null|crash\w*|wrong|stuck|twice|error|bug|broken)\b|\bdebug\b"
)
# A page or a game in the browser is something else, and so is a program with a numbered menu
_NO_PAGE_RE = re.compile(
    r"\b(?:android|ios|iphone|ipad|mobile app|phone app|flutter|react native|kotlin|swiftui|electron|desktop app|command line|cli"
    r"|(?:discord|telegram|slack|whatsapp|chat) ?bot|(?:browser|chrome|firefox) (?:extension|plugin)|backend|micro ?service"
    r"|(?:rest|graphql|express|fastapi|flask|web|json) api|unity|godot|unreal|arduino|esp32|raspberry)\b"
)
_NEW_THING_RE = re.compile(
    r"^(?:(?:please|pls|can you|could you|help me(?: to)?|i want(?: you)? to|i need|let'?s) )*(?:make|build|create|write|code|program|develop|start"
    r"|set up|generate|scaffold)?(?: me)? ?(?:an?|the|some|my|our) (?!.{0,30}\b(?:page|button|field|screen|endpoint|route|command|flag)\b)"
)
# Words that are only said about models that learn
LEARNS_RE = re.compile(
    r"\b(?:machine learning|deep learning|neural net\w*|classifiers?|epochs?|overfit\w*|data ?sets?|accuracy|sklearn"
    r"|(?:test|train|training|validation) (?:set|loss|accuracy|data|loop|run)|(?:my|the) training|scikit ?learn|pytorch"
    r"|tensorflow|keras|random forest|xgboost|cnn|lstm|transformer|hyperparameters?"
    r"|(?:my|the|our) (?:ml )?model (?:predict|learn|overfit|always|only)\w*)\b"
)
_WEB_STACK_RE = re.compile(
    r"\b(?:react|vue|angular|svelte|next ?\.?js|nuxt|django|flask|fastapi|spring ?boot|express|laravel|rails|web ?site|web ?page|html)\b"
)
# With one of these, somebody starts a project, and a page that opens with a double click is not enough
_FRAMEWORK_RE = re.compile(
    r"\b(?:react|vue|angular|svelte|next ?\.?js|nuxt|django|flask|fastapi|spring ?boot|express|laravel|rails|node ?\.?js)\b"
)
# "Update the year" has nothing to do with packages
_PACKAGES_RE = re.compile(
    r"\b(?:packages?|dependenc\w+|librar\w+|versions?|npm|pnpm|yarn|pip|uv|poetry|cargo|composer|gems?|maven|gradle|nuget"
    r"|lock ?file|modules?|plugins?|requirements|sdk|outdated|vulnerabilit\w+|deprecated|install\w*|upgrad\w+|node|python"
    r"|react|vue|angular|django|rails|laravel|spring|typescript|webpack|vite|tailwind|bootstrap|numpy|pandas|lodash)\b"
)
_EXPLICIT_PLAN_RE = re.compile(r"\b(?:step-by-step plan|plan to |plan first|before you write)\b")
_VERIFY_SYNTAX_RE = re.compile(r"\b(?:verify|check) the syntax\b")
# "Can you add ...", "how do I prevent ...". The verbs of the second group are also used for texts and queries
_ASK = (
    r"(?:(?:can|could|would|will) (?:you|u|we)(?: please| pls| also| maybe| just| quickly)*(?: help me)?(?: to)?"
    r"|help me(?: to)?|i(?:'?d like| want| need| have)(?: help)?(?: to)?|i'?m trying to|we (?:want|need|have) to"
    r"|how (?:do|can|could|should|would) (?:i|we)(?: properly| best| easily)?|let'?s(?: try)?|please"
    r"|is there a way to)"
)
_ADDS = (
    r"(?:add|allow|attach|detect|disable|enable|expose|extend|handle|hide|implement|include|limit|let|prevent"
    r"|remember|save|store|support|track|validate)"
)
_MAKES = r"(?:build|calculate|create|display|draft|export|format|generate|make|play|scaffold|send|show(?! me\b)|sort|write)"
_ADDS_RE = re.compile(
    rf"\b{_ASK} {_ADDS}(?:ing)?\b|^{_ADDS}\b"
    r"|^(?:show|display|put|list) .{3,60} (?:on|in|under|above|below|next to|beside) (?:the|each|every) "
    r"|^(?:show|display|warn|tell|notify|hide|disable|lock|remind|send|open|close|stop|play) .{3,60} (?:when|if|before|after|until|while|as long as|as soon as) "
)
_MAKES_RE = re.compile(
    rf"\b{_ASK} {_MAKES}(?:ing)?\b|\bi (?:need|want) (?:a|an|some) (?:new|quick|simple|small|custom)?\b"
)
# "Update the rate in billing.py". Skills that only look would keep the model from doing it
_EDITS_RE = re.compile(
    r"^(?:(?:quickly|just|only) )?(?:add|adjust|change|correct|decrease|delete|disable|edit|enable|fix|increase"
    r"|insert|lower|raise|remove|rename|replace|set|swap|switch|turn|update)\b(?! (?:nothing|me)\b)"
)
# "Rename total to sum_all". The names themselves say nothing
_RENAMES_RE = re.compile(r"^(?:rename|change the name of) (?:the )?(?:\S+ ){1,3}(?:to|into) \S")
# Somebody who asks for questions wants no work yet. Nobody else may get this skill, because it holds everything up
_ASK_FIRST_RE = re.compile(
    r"\b(?:ask|question|interview|grill|quiz) me\b.{0,60}\b(?:first|before|unclear|then|questions?|about (?:it|this|my|the))\b"
    r"|\b(?:first|before)\b.{0,60}\b(?:ask|question|interview|grill) (?:me|us)\b"
    r"|\bask (?:me )?(?:what|whatever|anything|everything|if|whether)\b.{0,40}\b(?:you need|is unclear|need to know|something is unclear)\b"
    r"|\bnot sure what i want\b.{0,20}\bask\b|\bclarify the (?:requirements|details|task) (?:with me )?(?:first|before)\b"
)
_ACTIONS = frozenset(
    """add build change check clean commit convert connect copy create delete deploy document draft edit
    extract fix format generate get give implement improve increase install integrate let link make
    merge migrate move optimize parse port put reduce refactor release remove rename replace resolve
    review revert rewrite run set setup show speed split start test translate undo update upgrade use
    write""".split()
)
# Those that say something should happen, but not that files should change
_ORDERS = _ACTIONS - {"fix", "check", "debug"} | {"keep", "stop", "store", "save", "take", "switch", "send"}
_NOT_IN_FILES = frozenset("check commit deploy draft get give let release review run show start test use".split())
# "Write" is in many messages, but the steps of this skill only fit a text that goes to somebody
_TO_SOMEBODY_RE = re.compile(
    r"\b(?:e-?mails?|mails?|letters?|messages?|msgs?|sms|whatsapp|text (?:to|for)|(?:post)?cards?|invit\w*|apolog\w*"
    r"|excuses?|applications?|appl(?:y|ying)|resign\w*|cancel\w*|complain\w*|reply|replies|respond|response"
    r"|congratulat\w*|condolences?|wish(?:es)?|thank(?:s| you)|recommendations?|landlord|boss|teacher|professor"
    r"|customers?|clients?|colleagues?|neighbou?rs?)\b"
)
# A built-in Chat skill needs the message to say clearly that it wants what the skill does. One everyday
# word such as "give" or "plan" is no sign of that, and a wrong skill is worse than none. A message that
# is one of the skill's examples needs no sign
_LANGUAGES = (
    r"(?:english|hindi|hinglish|french|spanish|german|italian|portuguese|dutch|swedish|polish|russian|greek|turkish"
    r"|arabic|hebrew|persian|urdu|bengali|tamil|telugu|marathi|gujarati|kannada|malayalam|punjabi|odia|nepali"
    r"|sanskrit|latin|chinese|mandarin|japanese|korean|thai|vietnamese)"
)
# What a text can be that somebody wants to have better
_TEXT = (
    r"(?:sentences?|text|paragraphs?|essay|e-?mail|message|letter|writing|english|wording|mistakes?|errors?|story"
    r"|report|intro\w*|ending|bio|resume|cv|speech|caption|application|post|draft)"
)
_CALCULATION_WORDS = (
    r"(?:how (?:many|much|long|far|old|fast)|sum of|average|total|area|perimeter|volume|percent\w*|divided"
    r"|multipl\w*|times|plus|minus|half|double|squared?|cubed?|remainder|interest|speed|distance|ratio|convert"
    r"|split|tip|km|kg|cm|mm|miles?|kilomet(?:er|re)s?|met(?:er|re)s?|grams?|lit(?:er|re)s?|feet|inch\w*"
    r"|celsius|fahrenheit|kelvin|pounds|euros?|rupees|dollars|km/h|mph)"
)
# A year is no number to calculate with
_NUMBER = r"(?<!\d)(?!(?:19|20)\d\d(?!\d))\d"
# What can be drawn step by step, so that "show me how" and "animate" ask for a picture of it
_DRAWABLE = (
    r"(?:sort\w*|search\w*|trees?|bst|stacks?|queues?|linked lists?|graphs?|algorithms?|recursion|traversal|bfs|dfs"
    r"|dijkstra\w*|shortest path)"
)
# "Show me the file", "draw up a contract" and "show my changes" are no pictures. Unlike the other signs
# below, this one is also needed in Code, where "animate the menu" is work on the files
_ASKS_FOR_PICTURE = re.compile(
    r"^(?!.*\bascii\b).*?(?:"
    r"\b(?:diagrams?|flow ?charts?|visuali[sz]\w*)\b"
    r"|(?:^|[.!?,] |\b(?:you|u|and|please|pls|plz|then|to|me) )draw(?!\w| up\b| (?:a )?(?:conclusion|attention|line between))"
    r"(?<!how to draw)"
    rf"|\banimat\w*\b.*\b{_DRAWABLE}\b|\b{_DRAWABLE}\b.*\banimat\w*|\banimate how\b"
    r"|\bplot\b(?=.*(?:\d|\bx\b|=|\bfunction|\bgraph|\bchart|\bsin|\bcos))|\b(?:draw|plot) (?:me )?(?:a|the) (?:graph|(?:(?:bar|line) )?chart)\b"
    rf"|\bshow (?:me )?(?:visually )?how\b(?:(?! to\b| do i\b| can i\b)|(?=.*\b{_DRAWABLE}\b))"
    r"|\b(?:as|with|in|using) an? (?:(?:bar|line) )?(?:picture|drawing|chart|graph|animation|timeline)\b"
    r"|\b(?:make|show|create|give)(?: me)? an? (?:bar|line) chart\b"
    r"|\bstill (?:do ?n[o']?t|don'?t|cannot|can'?t|not) (?:understand\w*|get(?:ting)? (?:it|this|that)|clear))",
    re.DOTALL,
)
# The request says so clearly that no word needs to speak against it
_ASKED_FOR_PICTURE = 2.0
# But "a chart with d3 in main.js" has to be programmed, while the skill puts a picture into the answer
_DRAWN_BY_CODE_RE = re.compile(
    r"\b(?:matplotlib|seaborn|plotly|bokeh|altair|ggplot2?|gnuplot|recharts|echarts|highcharts|apexcharts|mermaid"
    r"|graphviz|plantuml|tikz|webgl|opengl|pygame|manim|tkinter|(?:chart|d3|three|p5)\.?js|d3 (?:chart|graph|visual\w*))\b"
    r"|\b(?:with|in|using|by|as|an?) (?:pure |plain )?(?:d3|css|svg|canvas|latex)\b"
)
_DATA = r"\b(?:data|sales|revenue|statistics|stats|metrics|over time|per (?:hour|day|week|month|year))\b"
_CHART_RE = re.compile(
    r"(?<!flow )\bcharts?\b|\bplot(?:s|ted|ting)?\b|\b(?:bar|line) ?graphs?\b"
    rf"|\b(?:graphs?|visuali[sz]\w*)\b.*{_DATA}|{_DATA}.*\b(?:graphs?|visuali[sz]\w*)\b"
)
_IN_A_LANGUAGE_RE = re.compile(
    r"\b(?:components?|widgets?|scripts?|code)\b|\b(?:in|with|using|for) (?:python|pandas|numpy|javascript|typescript"
    r"|java|kotlin|swift(?:ui)?|dart|flutter|react|vue|svelte|angular|html|php|ruby|rust|go|c\+\+|c#|streamlit)\b"
)
_IN_THE_PROGRAM_RE = re.compile(
    r"\w\.(?:csv|tsv|xlsx?|json|sql|db|py|ipynb|[jt]sx?|html?|css|vue|svelte|php|rb|go|rs|java|kt|swift|dart|md)\b"
    r"|\b(?:in|into|on|to|for) (?:the|our|my|this|an?) (?:[\w-]+ ){0,3}(?:app|application|dashboard|(?:web)?page|(?:web)?site"
    r"|screen|panel|sidebar|tab|view|report|readme|docs|project)\b"
)
# "Apples 5, pears 3", "5 apples, 3 pears", "3, 5, 8" or a formula. Years are no values
_VALUE = _NUMBER + r"[\d.]*"
_OWN_VALUES_RE = re.compile(
    rf"{_VALUE}\S?\s*[,;]\s*(?:and )?[^\d,;]{{0,30}}{_VALUE}|{_VALUE}\s+[a-z]+\s*[,;]\s*{_VALUE}"
    rf"|{_VALUE}\s+(?:and )?(?:[a-z]+\s*[:=]?\s*)?{_VALUE}"
    r"|\by ?=|\bf\(x\)|\bx ?(?:[\^*+/]|- ?\d)|\dx\b|/ ?x\b|\b(?:sin|cos|tan|log|exp|sqrt) ?\(?x\b"
)
# The answer is to be a prompt for another model, and not the work that the prompt describes
_PROMPT = r"(?:prompts?|promts?|propmts?|prmpts?)"
# "Write a prompt for X", "my prompt is fine, ...", and not "the prompt router" or "prompt-handling code"
_AFTER_PROMPT = (
    r"(?=\s*(?:$|[.,:;!?\"'()]|(?:for|to|that|which|so|about|on|where|with|in|of|please|pls|plz|only|instead|ready"
    r"|i|we|you|u|and|or|now|here|below|like|more|less|better|clearer|shorter|longer|detailed|stronger|simpler"
    r"|easier|good|great|perfect|specific|precise|professional|bana\w*|likh\w*|de|do|dedo|chahiye|ke|ka|ki)\b"
    r"|work (?:better|well)\b|templates?\b(?!\s*(?:engines?|code|files?|class\w*|functions?|loaders?|system|in the)\b)))"
    r"(?!\s*(?:for|to|before|asking) (?:confirm\w*|the user|users?|passwords?|input)\b)"
)
# Words such as "detailed", "3d game" or "claude code" in front of it, but no other request
_BEFORE_PROMPT = (
    r"(?:(?!(?:for|of|in|on|to|from|with|that|which|and|or|this|the|my|our|your|is|was|it|me|an?|then|also|so|but|please"
    r"|write|give|make|create|generate|build|fix|add|implement|deploy|refactor)\b)[\w'-]+,? ){0,5}?"
)
_PROMPT_WANTED_RE = re.compile(
    # A new one
    r"\b(?:give|giv|gimme|gib|write|wrte|make|mak|create|creat|generate|genrate|draft|craft|compose|prepare|design"
    r"|produce|suggest|need|want|get|send|provide|frame|formulate|come up with|share|build)(?: me| us| u)?"
    r"(?: (?:a|an|one|some|another|ek|the best|the perfect|the full|the complete|\d+))? "
    rf"{_BEFORE_PROMPT}{_PROMPT}\b{_AFTER_PROMPT}"
    rf"|\b(?:write|draft|craft|compose|generate|create|give)(?: me)? the {_PROMPT}\b{_AFTER_PROMPT}"
    # One that is there already
    r"|\b(?:improve|refine|rewrite|re-write|enhance|polish|expand|optimi[sz]e|upgrade|tune|tweak|strengthen|tighten"
    r"|shorten|clean up|fix|review|critique|rate|check|edit|update|extend|elaborate|detail|make|rework|redo|perfect)"
    r"(?: up)? (?:my|this|the|our|that|these|those|existing|current|your|above|below|following|dis|ths|dat|mera|meri)"
    r"(?: (?:existing|current|old|original|own|above|below|following|system|whole|full|first|last|new|claude|chatgpt"
    rf"|gpt|agent|coding|image))*? {_PROMPT}\b{_AFTER_PROMPT}"
    rf"|\b(?:my|this|the) {_PROMPT} (?:is|feels|looks|seems|sounds) (?:too |very |so |really |a bit |kind of )?"
    r"(?:vague|weak|bad|short|long|unclear|generic|confusing|messy|basic|simple|poor|lazy)\b"
    rf"|^(?:is|are) (?:this|my|the|these) {_PROMPT} (?:good|ok|okay|fine|clear|detailed|enough|right)\b"
    rf"|\b(?:better|improved|stronger|clearer|longer|shorter|detailed|new) version of (?:my|this|the|that) {_PROMPT}\b"
    rf"|\badd (?:more )?(?:details?|context|examples|constraints|steps|criteria) to (?:my|this|the) {_PROMPT}\b"
    rf"|\b(?:write|give|make|send|create)\b.{{0,60}}\bas an? (?:[\w-]+ )?{_PROMPT}\b"
    rf"|\b(?:turn|convert|change|transform) (?:this|it|that|these|those|them|my|the)(?: [\w'-]+){{0,3}}? (?:in)?to"
    rf" (?:an? |one )?(?:[\w'-]+ ){{0,2}}?{_PROMPT}\b"
    # Nothing else
    rf"|\b{_PROMPT} only\b|\b(?:only|just|nothing but) (?:write |give (?:me )?)?(?:the |a |one )?{_PROMPT}\b"
    rf"|\b{_PROMPT},? (?:and )?not (?:the )?(?:code|implementation)\b|\b{_PROMPT} instead\b"
    rf"|\bhelp me (?:to )?(?:write an? |make an? )?{_PROMPT}\b(?! (?:router|cach|handl))|\bprompt[- ]?engineer (?:this|it|my|that|for)\b"
    rf"|\b(?:ek|mujhe|muje|koi) (?:[\w'-]+ ){{0,3}}?{_PROMPT}\b|\b{_PROMPT} (?:bana\w*|likh\w*|de|do|dedo|chahiye|chaiye)\b"
    r"|^(?:(?:a|an|one|ek|good|better|detailed|full|proper|system|quick|short|long|master|mega|claude|gpt|chatgpt|cursor"
    rf"|codex|gemini|llm|ai|agent|coding) ){{0,3}}{_PROMPT} (?:for|to) (?!(?:confirm\w*|the user|users?|passwords?|input)\b)"
)
# "Update the system prompt in prompt.py" is work on the program
_IN_THE_CODE_RE = re.compile(
    r"\b[\w/-]+\.(?:py|tsx?|jsx?|rs|go|java|kt|rb|php|cpp|c|h|cs|swift|vue|svelte|json|ya?ml|toml)\b"
    r"|\b(?:in|of|from|inside) (?:the|this|our) (?:code(?:base)?|repo\w*|project|app|backend|frontend|engine|source|harness)\b"
)
# "..., then build it" asks for more than the prompt
_THEN_DO_IT_RE = re.compile(
    r"\b(?:then|and then|after that|afterwards|also)\s+(?:please )?(?:build|implement|run|do|make|code|apply|execute|use)"
    r" (?:it|that|this|the prompt|them)\b"
)


def _asked_prompt(plain: str, words: str) -> tuple[bool, bool]:
    """Tell whether a prompt is the answer that is wanted, and whether nothing else is asked for.

    In "give me a prompt that says: build a chess game", what comes after is the content of the prompt.
    """
    found = _PROMPT_WANTED_RE.search(plain) or _PROMPT_WANTED_RE.search(words)
    if not found:
        return False, False
    head, rest = (plain[: found.start()], plain[found.end() :]) if found.string is plain else ("", "")
    # "How do I write good prompts?" asks how, unless it says for what
    if re.search(r"\bhow (?:do|can|should|would|could) (?:i|we|you|one) $|\bhow to $|\btips (?:on|for) $", head) and not re.match(
        r"\s*(?:for|to|that|which)\b", rest
    ):
        return False, False
    new_one = re.search(r"\b(?:a|an|one|some|me|us|u|ek|mujhe)\b", found[0])
    if _IN_THE_CODE_RE.search(head) or (_IN_THE_CODE_RE.search(rest) and not new_one):
        return False, False
    # "1. build a game 2. deploy it. Turn this list into a prompt": what comes before is its content
    about_what_came = re.search(r"\b(?:this|these|those|them|it|that|above)\b", found[0])
    orders = not about_what_came and any(
        part.split() and part.split()[0] in _ACTIONS - {"give", "write", "make", "create", "generate", "get", "draft"}
        for part in (_POLITE_RE.sub("", p.strip(), count=1) for p in _PART_RE.split(head))
    )
    return True, not (orders or _THEN_DO_IT_RE.search(rest))


_CHAT_ASKS_FOR = {
    "show-it": _ASKS_FOR_PICTURE,
    "prompt-creator": _PROMPT_WANTED_RE,
    # Without this, it would be next in line for what the gates of the other skills keep out
    "web-research": re.compile(
        r"\b(?:search\w*|look\w* (?:\w+ ){0,2}up|google|online|internet|web(?:site)?|brows\w*|https?|url|link|latest"
        r"|newest|current\w*|news|today\w*|tonight|tomorrow|this (?:week|month|year)|right now|weather|price\w*"
        r"|releas\w*|version|official|docs|documentation|find out|who (?:won|is winning)|scores?)\b"
    ),
    "compare-options": re.compile(
        r"\b(?:compar\w*|vs|versus|differences?|pros and cons|(?:dis)?advantages|downsides|better than|or better"
        r"|better\b.* or|which\b.*\bbetter|which (?:one|is (?:more|less|faster|cheaper))"
        r"|what should i (?:choose|pick|buy|get)|help me (?:to )?(?:choose|decide|pick)|decide between"
        r"|speaks for|is .{1,30} worth|should (?:i|we) (?:buy|get|choose|pick|take|go|use|learn|study|join)\b.* or"
        r"|enough or|or to buy|recommend)\b"
        # Nothing but two things to choose from
        r"|^(?!.*\b(?:yes or|or not|or false|or so|more or less)\b)(?:[\w']+ ){1,2}or [\w']+(?: [\w']+)?"
        r"(?: (?:for|to)\b.*)?\?*$"
    ),
    "explain-simply": re.compile(
        r"\b(?:explain\w*|meaning of|what (?:does|do|is meant by)\b.*\b(?:mean|stand for)|teach me|teacher|eli5"
        r"|(?:put|say|tell|describe)\b.*\bsimply|simplify|simple(?: please| words| terms| language| way)"
        r"|like i(?:'?m| am) (?:five|\d+)|how (?:does|do)\b.*\bwork|break down how|the idea behind|no idea what"
        r"|confused about|(?:do not|don'?t|can'?t|cannot) (?:understand|get)|(?:need|help me) (?:to )?understand"
        r"|clarify)\b"
    ),
    "quiz-me": re.compile(
        r"\b(?:quiz\w*|test (?:me|my|of me)|(?:little|small|short|quick|mock) test"
        r"|ask(?:ing)? me (?:\w+ ){0,3}(?:questions?|about|something|things)"
        r"|(?:mock interview|interview me|take my interview|interview (?:prep\w*|practi[cs]e|questions))"
        r"|(?:prepare|practi[cs]e|ready)\b.*\binterview|flash ?cards?|mock (?:viva|exam)|exam questions?|examen\b"
        r"|(?:practi[cs]e|vocabulary) questions|multiple choice|questions about this|prepare me|drill me|examine me"
        r"|check (?:if|whether|what) i (?:know|understood|understand|remember)|preguntame"
        r"|(?:revise|practi[cs]e)\b.*\b(?:test|exam|vocabulary|with me)"
        r"|help me (?:to )?(?:revise|practi[cs]e|study for))\b"
    ),
    "rewrite": re.compile(
        r"\b(?:rewrit\w*|reword\w*|rephras\w*|paraphras\w*|proof ?read\w*|spelling|shorten|polish\b(?! to)"
        r"|(?:check|correct|fix|improve|wrong)\b.*\bgrammar|grammar (?:check|mistakes?|errors?|right|ok)|(?:my|the|this) grammar"
        r"|correct (?:my|this|the|these|it)\b|simpl(?:e|er) (?:words|english|language)|simplify|tone|soften"
        r"|tighten|wordy|filler words|repetition|less formal|easier to read|full sentences"
        r"|write (?:this|it) (?:\w+ ){0,3}(?:better|way)"
        rf"|(?:fix|check|improve|edit) (?:\w+ ){{0,3}}{_TEXT}|{_TEXT}\b.{{0,40}}\b(?:fix|improve|change) (?:it|that)"
        rf"|is (?:this|my) (?:\w+ )?{_TEXT} (?:right|correct|ok\w*|good)|is my english"
        r"|(?:make|sound(?:s)?)\b.{0,30}\b(?:shorter|longer|clearer|stronger|polite\w*|formal|professional"
        r"|friendlier|friendly|natural|human|confident|convincing)"
        rf"|make (?:my|this|the) (?:\w+ ){{0,2}}{_TEXT}\b|sound(?:s)? (?:more|less|like)|say (?:this|it) in a)\b"
    ),
    "solve-steps": re.compile(
        # Numbers with words of maths, a percentage or a calculation
        rf"^(?=.*{_NUMBER})(?=.*\b{_CALCULATION_WORDS}\b)|\d\s*%|\d\s*[+*=^×÷]\s*\(?\d|\d\s*[a-z]\s*[-+=]\s*\d"
        r"|\d\s+[-/x]\s+\d|\b(?:solv\w*|calculat\w*|equations?|puzzle|riddle|probability|derivative|integral"
        r"|fractions?|square root|factorial|proof|average of|area of|chance (?:to|of)|how (?:many|long)\b.*\b(?:until|take|save)"
        r"|how much\b.*\b(?:need|use)|how many calories|(?:physics|maths?) problem|when does it arrive|what time is it when)\b"
    ),
    "summarize": re.compile(
        r"\b(?:summar(?:y|i\w*|se\w*|ize\w*)|summer[iy][sz]\w*|sum(?:ming)? (?:\w+ )?up|tl ?;? ?dr|gist|recap|condense"
        r"|shorten|abstract|(?:key|main) (?:points?|ideas?|takeaways|arguments)|short version|(?:boil|cut) (?:this|it) down"
        r"|most important|whats important|bullet points|(?:in|to) (?:\d+|one|two|three|four|five) sentences?|in short$"
        r"|sentences about this|what (?:is|does) (?:this|the|that) (?:\w+ )?(?:about|say)|what (?:is|was) (?:in this|decided)"
        r"|what did they|what happens in this|overview of this|pull out|conclusion|arguments of|notes from"
        r"|(?:no|dont have|don't have) time|things i (?:have|need) to know|what do i need to know|what the .{1,30} want)\b"
    ),
    "linux-help": re.compile(
        r"\b(?:linux|ubuntu|debian|fedora|gnome|terminal|sudo|apt(?:-get)?|snap|flatpak|appimage|systemctl|cron\w*|chmod|chown"
        r"|grub|kernel|command not found|permission denied|bootable|tar\.gz"
        # Things of a computer count when something is wrong with them or somebody asks how
        r"|(?:my|the|no|how|which)\b.*\b(?:wi-?fi|bluetooth|drivers?|printer|touchpad|usb)"
        r"|(?:wi-?fi|bluetooth|drivers?|printer|touchpad|usb)\b.*\b(?:not|stopped|broken|gone|problems?)"
        r"|(?:un)?install\w*|disk (?:space|is full)|(?:free|more) (?:up )?space|running processes|kill a process|ip address"
        r"|(?:laptop|computer|pc)\b.*\b(?:slow\w*|hot|freez\w*|hangs?|sound)|speed up my (?:laptop|computer|pc)|sound is gone"
        r"|screen stays black)\b|\.deb\b|\bdeb file"
    ),
    "study-plan": re.compile(
        r"\b(?:(?:time ?table|schedule|routine|plan)\b.*\b(?:exams?|study\w*|revis\w+|school|semester|subjects?|test|finals|learn)"
        r"|(?:exams?|study|revision|semester|subjects?|finals|test|syllabus|learn)\b.*\b(?:time ?table|schedule|plan|routine|weeks)"
        r"|(?:how|when) should i (?:study|revise|learn)|(?:hours|what) (?:should i|to) study)\b"
    ),
    "short-notes": re.compile(
        r"\b(?:(?:short|quick|exam|revision|study|class|school) notes|notes (?:on|about|for|of)|important points)\b"
    ),
    "translate": re.compile(
        rf"\b(?:translat\w*|english version|how would an? \w+ say|into {_LANGUAGES})\b"
        rf"|^{_LANGUAGES} please|\bwhat does \w+ mean\b"
        # "In French" asks for a translation, "speak in French" and "a story in French" do not
        r"|^(?!.*\b(?:write|speak\w*|reply|answer|talk\w*|learn\w*|chat|story|poem|essay|song|books?|movies?)\b)"
        rf".*\b(?:in|to) {_LANGUAGES}\b|\b(?:this|that|it) (?:in|to) {_LANGUAGES}\b"
    ),
}
_PART_RE = re.compile(r"[.!?;,:]+\s+|\s+(?:and|then|so)\s+")
_SMALL_TALK_RE = re.compile(
    r"^(?:(?:ok|okay|yes|yep|yeah|no|sure|cool|great|nice|perfect|good|thanks|thank you|thx|ty|hi|hello|hey|"
    r"continue|go on|go ahead|do it|next|please|pls|hmm|lol|awesome|got it|sounds good|carry on|keep going)[\s,.!]*)+$"
)
# Too short for the general search for typos, but common
_SMALL_TYPOS = {"teh": "the", "hte": "the", "adn": "and", "nad": "and", "taht": "that", "thsi": "this", "fo": "of"}
# A wish such as "dont chnage anyting" must not be missed because of one letter
_SMALL_TYPOS |= {
    typo: word
    for word, typos in {
        "change": "chnage chagne chnge cahnge chaneg",
        "changing": "chnaging chaging changeing chaning cahnging",
        "changes": "chnages cahnges changs",
        "touch": "toch tuch tocuh touhc toutch",
        "edit": "eidt edti eddit",
        "modify": "modifiy modfiy mofify modifi",
        "anything": "anyting anythign anythin anyhting anythng enything",
        "without": "witout wihtout withot withouth whithout wthout",
        "dont": "dnt donot dotn dond",
    }.items()
    for typo in typos.split()
}
_SMALL_TYPOS_RE = re.compile(r"\b(?:" + "|".join(_SMALL_TYPOS) + r")\b")
# Lists of tasks are shorter than this. Longer ones are pasted data
_MAX_LIST = 6_000
# Scores only mean something compared with each other. A typical good match gets 2 to 6
_SETUP_ERROR, _ERROR, _SEVERAL_TASKS, _ONE_TASK, _ONLY_LOOK = 8.0, 5.0, 16.0, 1.5, 1.5
_GENERAL_QUESTION, _QUESTION, _NOT_HERE = 2.0, 0.5, 0.5
# Points for skills that fix when something is broken, and for skills that make something when that is asked
_FIXES, _NOT_BROKEN = 0.8, 0.4
# When somebody only tells what happens, it is most often a wrong result
_SOMETHING_HAPPENS = 0.7
_ADDS_SOMETHING, _MAKES_SOMETHING, _NOT_TALK = 1.0, 0.5, 1.0
# More than words can weigh, but an example of the skill still wins
_NOT_ONLY_LOOK = 10.0
_RENAMES = 1.5
# "Remove the old styles" is work on what exists
_NOT_FROM_NOTHING = 1.0
# These begin with nothing and say themselves how
FROM_NOTHING = frozenset("web-and-games algorithm college-program machine-learning".split())
# An app for a phone is no web page
_ANOTHER_KIND, _HARDLY = 4.0, 2.0
# Most new things are features, so without better signs it is one
_A_FEATURE = 0.5
# A prompt to write is clearer than every word of the task it describes
_A_PROMPT = 4.0
# Skills that need a clear sign also in Code
_ALWAYS_GATED = frozenset(("show-it", "prompt-creator"))
# Small calibrated bonus when a built-in Chat skill passes its strict `_CHAT_ASKS_FOR` intent gate
_CHAT_INTENT = 1.15
# Long messages have much background: only so many words count, the others not at all
_STRONGEST = 8
# How much words count that hardly ever appear with a skill
_AGAINST = 0.3
# How much a word counts that is not one of the typical words of any skill, such as "just" or "need"
_ORDINARY = 0.5
# Skills of one group share this part of what a word says: "stuck" speaks for everything that fixes
_SHARED = 0.3
# A lower score than this is chance, and no skill is better than a random one
_ENOUGH = -0.5
# The request is at the start or at the end of a long message, the rest is mostly pasted
_FIRST_WORDS, _LAST_WORDS = 70, 40
# A message that is one of the examples always gets that skill
_KNOWN_MESSAGE = 30.0
# The words the user chose for a skill win over the examples
_OWN_WORDS = 100.0
_NEVER = 1000.0
# Said in every kind of message, so they say nothing about what is wanted
_FILLERS = frozenset(
    """actually asap basically bhai bro btw buddy dude hey idk kinda lol mate ngl omg pls please plss plz
    really sir thx ty uh um very""".split()
)
_GLUE = frozenset(
    """a an and are at be but can did do does for from has have here how i im in is it its me my no not now of
    on or our so some that the them then there these they this to us was we what when where which who why
    will with you your ?""".split()
)


@dataclass(frozen=True)
class Situation:
    """What the app knows besides the message itself."""

    chat_only: bool = False
    web_enabled: bool = False
    has_archives: bool = False
    model_switched: bool = False
    # The last step before this message failed
    recent_error: bool = False
    plan_mode: bool = False


def last_step_failed(steps: Sequence[StepRecord]) -> bool:
    """Return whether the newest step went wrong. Pressing Stop is no error."""
    return bool(steps) and steps[-1].status in ("ERROR", "BLOCKED")


@dataclass
class Match:
    """How well one skill fits, and why."""

    skill: SkillDocument
    score: float
    reasons: list[str] = field(default_factory=list)
    # The words of the task it is for, if a message holds several
    task: str = ""
    # It only stands beside another skill, because of a single sign
    extra: bool = False


# ---------------------------------------------------------------- words


def _split(text: str) -> list[str]:
    return _WORD_RE.findall(_HYPHEN_RE.sub(" ", text.lower()))


def stem(word: str) -> str:
    """Cut endings, so that `tests`, `testing` and `tested` count as the same word."""
    word = word.replace("'", "")
    for ending in ("ing", "ed", "es", "s"):
        if word.endswith(ending) and len(word) - len(ending) >= 3 and not word.endswith(("ss", "eed", "us", "is")):
            word = word[: -len(ending)]
            break
    if len(word) > 3 and word[-1] == word[-2] and word[-1] not in "sl":
        word = word[:-1]
    if word.endswith("i"):
        word = word[:-1] + "y"
    return word.removesuffix("e") if len(word) > 3 else word


def _slips(a: str, b: str, limit: int) -> int:
    """Count the slips between two words, up to `limit` + 1. Swapped letters are one slip."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    before: list[int] = []
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        older, before, row = before, row, [i]
        for j, y in enumerate(b, 1):
            cost = min(before[j] + 1, row[j - 1] + 1, before[j - 1] + (x != y))
            if i > 1 and j > 1 and x == b[j - 2] and a[i - 2] == y:
                cost = min(cost, older[j - 2] + 1)
            row.append(cost)
        if min(row) > limit:
            return limit + 1
    return min(row[-1], limit + 1)


# The rows of a keyboard, eleven keys each
_KEYS = "qwertyuiop asdfghjkl  zxcvbnm"


def _is_slip(typed: str, meant: str) -> bool:
    """Tell whether a finger slipped once: letters swapped, left out or doubled, or the key next to it."""
    start = next((i for i, (a, b) in enumerate(zip(typed, meant, strict=False)) if a != b), min(len(typed), len(meant)))
    a, b = typed[start:], meant[start:]
    if len(a) != len(b):
        return a == b[1:] or (a[1:] == b and typed[start - 1 : start] == a[:1])
    if a[1:] != b[1:]:
        return a[1::-1] == b[:2] and a[2:] == b[2:]
    row, key = divmod(_KEYS.find(a[:1]), 11)
    other_row, other_key = divmod(_KEYS.find(b[:1]), 11)
    return (abs(row - other_row) <= 1 and abs(key - other_key) <= 1) or {*a[:1], *b[:1]} <= set("aeiou")


def nearest_word(word: str, known: Iterable[str]) -> str | None:
    """Return the known word that was probably meant. `known` starts with the most frequent ones."""
    if len(word) < 4 or not word.isalpha():
        return None
    best, found = 3, None
    for other in known:
        if len(other) < 4 or other[0] not in word[:2] or abs(len(other) - len(word)) > 2:
            continue
        if _is_slip(word, other):
            return other
        # In short words, two slips would make almost anything out of anything
        if len(word) >= 8 and (slips := _slips(word, other, 2)) < best:
            best, found = slips, other
    return found


# "In java" and "in python" are said about everything, so a language hardly tells what is wanted
_LANGUAGE_STEMS = frozenset(
    stem(word)
    for word in "java python c c++ cpp c# rust go golang php ruby kotlin swift javascript js typescript ts".split()
)


def _pairs(stems: Sequence[str]) -> list[str]:
    return [f"{a} {b}" for a, b in zip(["^", *stems], [*stems, "$"], strict=True)]


class _Examples:
    """Counts in how many example messages of each skill a word or a pair of words appears."""

    def __init__(self, given: dict[str, Examples], groups: dict[str, str]) -> None:
        texts = [(name, text) for name, found in given.items() for text in found.messages]
        typical = [(name, word) for name, found in given.items() for word in found.words]
        # Three times, because typical words say more than words that just happen to be in a message
        texts += typical * 3
        self.rows = [(name, frozenset(self._parts(text))) for name, text in texts]
        self.whole = {tuple(self._stems(text)): name for name, text in reversed(texts)}
        self.typical = frozenset(
            part for _, text in typical for part in self._parts(text) if part[0] != "^" and part[-1] != "$"
        )
        self.sizes = Counter(name for name, _ in self.rows)
        self.seen: Counter[str] = Counter()
        self.by_skill: dict[str, Counter[str]] = defaultdict(Counter)
        for name, parts in self.rows:
            self.seen.update(parts)
            self.by_skill[name].update(parts)
        self.group = {name: groups.get(name, name) for name in self.sizes}
        self.group_sizes: Counter[str] = Counter()
        self.by_group: dict[str, Counter[str]] = defaultdict(Counter)
        for name, size in self.sizes.items():
            self.group_sizes[self.group[name]] += size
            self.by_group[self.group[name]].update(self.by_skill[name])
        words = Counter(w for _, text in texts for w in _split(text))
        self.words = [w for w, _ in words.most_common()]
        self.known = frozenset(self.words) | {stem(w) for w in self.words}
        self._weighed: dict[str, dict[str, float]] = {}
        self._corrected: dict[str, str] = {}

    @staticmethod
    def _stems(text: str) -> list[str]:
        return [stem(w) for w in _split(text) if w not in _FILLERS]

    def _parts(self, text: str) -> list[str]:
        stems = self._stems(text)
        return stems + _pairs(stems)

    def correct(self, word: str) -> str:
        """Put a typo right, if the word looks like one."""
        if word not in self._corrected:
            if len(self._corrected) > 5_000:  # the app runs for days
                self._corrected.clear()
            self._corrected[word] = nearest_word(word, self.words) or word
        return self._corrected[word]

    def _weigh(self, part: str, skip_name: str | None, skipped: bool) -> dict[str, float]:
        """Return how much a word speaks for each skill, or against it."""
        seen = self.seen[part] - skipped
        if seen <= 0:
            return {}
        usual = seen / (len(self.rows) + 1)

        def often(counts: Counter[str], size: int, left_out: bool) -> float:
            return (counts[part] - (left_out and skipped) + usual) / (size - left_out + 1) / usual

        skills = {n: often(self.by_skill[n], size, n == skip_name) for n, size in self.sizes.items()}
        skip_group = self.group[skip_name] if skip_name else None
        groups = {g: often(self.by_group[g], size, g == skip_group) for g, size in self.group_sizes.items()}
        # A word that appears with every skill says little. One that appears with a single skill says much
        total = sum(skills.values())
        spread = -sum(v / total * math.log(v / total) for v in skills.values()) / math.log(len(skills))
        weight = math.sqrt(max(0.0, 1 - spread))
        if part in _LANGUAGE_STEMS:
            weight *= 0.25
        # A word from a single example may be chance, and pairs repeat what the words said
        weight *= seen / (seen + 1) * (0.6 if " " in part else 1.0) * (1.0 if part in self.typical else _ORDINARY)
        return {
            n: weight * ((1 - _SHARED) * math.log(v) + _SHARED * math.log(groups[self.group[n]]))
            for n, v in skills.items()
        }

    def scores(
        self, stems: Sequence[str], leave_out: int | None = None
    ) -> dict[str, tuple[float, dict[str, float]]]:
        """Return how much each skill's examples look like these words, and what each word added.

        `leave_out` ignores the example message with this number, to test the method with messages
        it does not know.
        """
        parts = dict.fromkeys([*stems, *_pairs(stems)])
        weights: dict[str, dict[str, float]] = {}
        for part in parts:
            if leave_out is not None:
                name, skipped = self.rows[leave_out]
                weights[part] = self._weigh(part, name, part in skipped)
            elif part in self.seen:
                if part not in self._weighed:
                    self._weighed[part] = self._weigh(part, None, False)
                weights[part] = self._weighed[part]
        size = math.sqrt(min(max(1, len(parts)), 12))
        result = {}
        for name in self.sizes:
            added = {part: found[name] for part, found in weights.items() if found}
            ordered = sorted(added.values())
            against = sum(v for v in ordered if v < 0)
            result[name] = ((sum(v for v in ordered[-_STRONGEST:] if v > 0) + _AGAINST * against) / size, added)
        return result


@lru_cache(maxsize=1)
def examples() -> _Examples:
    """Return the counted example messages of the built-in skills."""
    return _Examples(example_messages(), {name: s.group for name, s in builtin_skills().items()})


# ---------------------------------------------------------------- the message


@dataclass(frozen=True)
class _Message:
    # As typed, with typos put right
    words: list[str]
    plain: str  # all of it in small letters, without accents
    clauses: list[list[str]]
    failed: bool
    setup_failed: bool
    leave_alone: bool
    # Something does not work, something is to be added, something is to be made
    broken: bool
    adds: bool
    makes: bool
    edits: bool
    renames: bool
    asks: bool
    # It tells what happens, and wishes nothing
    happens: bool
    # A sentence begins with `fix`, `please add`, `can you rename` and the like
    orders_change: bool
    in_general: bool
    about_project: bool
    tasks: int
    empty: bool
    # The answer is to be a prompt for another model, and maybe nothing else
    wants_prompt: bool = False
    only_prompt: bool = False


def _count_tasks(text: str, asks: bool) -> int:
    """Count separate requests: list items, or sentences and clauses that start with an action."""
    # "What does this do?" with a list below asks about the list
    items = 0 if asks else len(_LIST_ITEM_RE.findall(text))
    clauses = re.split(r"[\n.;,:]|\b(?:and then|then|and also|also|and)\b", text.lower())
    starts = (_FIRST_ACTION_RE.match(clause) for clause in clauses)
    return max(items, sum(bool(m) and m[1] in _ACTIONS for m in starts))


def _read(text: str, own: Sequence[str]) -> _Message:
    """Take a message apart. `own` are words the user chose, which are no typing mistakes."""
    prose = _CODE_BLOCK_RE.sub(" ", text)
    lines = [line for line in prose.splitlines() if not _OUTPUT_LINE_RE.match(line)]
    # A long stretch without spaces is no word, and would make the patterns below slow
    typed = [(word[:80], number) for number, line in enumerate(lines) for word in line.split()]
    if len(typed) > _FIRST_WORDS + _LAST_WORDS:
        typed = [*typed[:_FIRST_WORDS], (".", typed[_FIRST_WORDS - 1][1]), *typed[-_LAST_WORDS:]]
    in_lines = "\n".join(" ".join(word for word, _ in line) for _, line in groupby(typed, key=itemgetter(1)))
    # Without accents, because the words are compared letter by letter
    said = unicodedata.normalize("NFKD", in_lines.lower().replace("’", "'"))
    said = "".join(c for c in said if not unicodedata.combining(c))
    said = _SMALL_TYPOS_RE.sub(lambda m: _SMALL_TYPOS[m[0]], said)
    plain = said.replace("\n", " ")
    learned = examples()

    def corrected(part: str) -> list[str]:
        found = []
        for word in _split(part):
            if word not in _FILLERS:
                known = word in learned.known or word in own or stem(word) in learned.known
                found.append(word if known else (nearest_word(word, own) or learned.correct(word)))
        return found

    words = corrected(plain)
    clauses = [c for part in _CLAUSE_RE.split(plain) if len(c := corrected(part)) > 2]
    request = _POLITE_RE.sub("", plain.strip(), count=1)
    first = request.split()[0] if request.split() else ""
    asks = bool(_ASKING_RE.match(request)) or (plain.strip().endswith("?") and first not in _ACTIONS)
    in_general = bool(_IN_GENERAL_RE.search(plain)) and not _THIS_PROJECT_RE.search(plain)
    failed, setup_failed = bool(_ERROR_RE.search(text)), bool(_SETUP_ERROR_RE.search(text))
    parts = [_POLITE_RE.sub("", part.strip(), count=1) for part in _PART_RE.split(plain)]
    orders = [part for part in parts if part.split() and part.split(maxsplit=1)[0] in _ACTIONS - _NOT_IN_FILES]
    makes = bool(_MAKES_RE.search(plain))
    wants_prompt, only_prompt = _asked_prompt(plain, " ".join(words))
    return _Message(
        words=words,
        plain=plain,
        clauses=clauses,
        failed=failed,
        setup_failed=setup_failed,
        leave_alone=wants_no_changes(said, parts, orders, makes, asks),
        broken=bool(_BROKEN_RE.search(_ONLY_A_CONDITION_RE.sub(" ", plain) if first in _ORDERS else plain)),
        adds=bool(_ADDS_RE.search(plain)),
        makes=makes,
        edits=bool(_EDITS_RE.match(request)),
        renames=bool(_RENAMES_RE.match(request)),
        asks=asks,
        happens=bool(_HAPPENS_RE.search(plain.strip())) and not _WISH_RE.search(plain) and not _RESOLVED_RE.search(plain),
        orders_change=bool(orders),
        in_general=in_general,
        about_project=bool(_HERE_RE.search(plain)) and not in_general,
        tasks=max(_count_tasks("\n".join(lines)[:_MAX_LIST], asks), 3 * bool(_SO_MANY_THINGS_RE.search(plain))),
        # Somebody who pastes nothing but an error wants it fixed
        empty=not (plain.strip() or failed or setup_failed) or bool(_SMALL_TALK_RE.match(plain.strip())),
        wants_prompt=wants_prompt,
        only_prompt=only_prompt,
    )


# ---------------------------------------------------------------- the user's own words


def _phrase(text: str) -> list[tuple[str, str]]:
    words = [(w, stem(w)) for w in _split(text)]
    # "fix the login" also fits "fix login"
    return [w for w in words if w[0] not in _GLUE] or words


def _contains(phrase: Sequence[tuple[str, str]], stems: Sequence[str]) -> bool:
    """Look for the words of a phrase in order, with at most two other words between them."""
    for start in range(len(stems)):
        at = start
        for index, (_, wanted) in enumerate(phrase):
            window = range(at, min(at + (1 if index == 0 else 3), len(stems)))
            hit = next((i for i in window if stems[i] == wanted), None)
            if hit is None:
                break
            at = hit + 1
        else:
            return bool(phrase)
    return False


def _match_own_words(skill: SkillDocument, stems: Sequence[str]) -> Match:
    """Compare a message with the words, the name and the description of one of the user's skills.

    An own version of a built-in skill is found with the same examples as before. So only the words
    count that the user added, or a skill called `database` would be used for every database.
    """
    match = Match(skill, 0.0)
    for raw in skill.triggers:
        phrase = _phrase(raw.rstrip("!"))
        if _contains(phrase, stems):
            match.score += 1.0 + 0.5 * raw.endswith("!") + 0.5 * (len(phrase) - 1)
            match.reasons.append(raw.rstrip("!").strip())
    replaces_one = skill.name in examples().sizes
    name = _phrase(skill.name.replace("-", " ").replace("_", " "))
    if not replaces_one and _contains(name, stems):
        match.score += 1.0
        match.reasons.append(skill.name)
    if not replaces_one and not skill.triggers:
        about = {s: w for w, s in _phrase(skill.description) if len(w) > 3 and examples().seen[s] < 25}
        shared = [w for s, w in about.items() if s in stems]
        if len(shared) >= 2:
            match.score += 0.5 * len(shared)
            match.reasons += shared
    if match.score:
        match.score += _OWN_WORDS
    return match


# ---------------------------------------------------------------- choosing


def rank_skills(
    text: str, skills: Collection[SkillDocument], now: Situation, leave_out: int | None = None
) -> list[Match]:
    """Return the skills that fit a message, best first. `leave_out` is for tests, see `scores`."""
    learned = examples()
    own = [
        w
        for s in skills
        if s.source != "builtin"
        for part in (*s.triggers, s.name, s.description)
        for w in _split(part)
    ]
    message = _read(text, own)
    if message.empty:
        return []
    stems = [stem(w) for w in message.words]
    scores = learned.scores(stems, leave_out)
    if len(message.clauses) > 1:  # what is wanted is often said in one part of a long message
        parts = [learned.scores([stem(w) for w in c], leave_out) for c in message.clauses]
        scores = {
            name: (score + max(part[name][0] - part[NO_SKILL][0] for part in parts), added)
            for name, (score, added) in scores.items()
        }
    known_as = learned.whole.get(tuple(stems)) if leave_out is None and stems else None
    if known_as:
        scores[known_as] = (scores[known_as][0] + _KNOWN_MESSAGE, scores[known_as][1])
    typed = {stem(w): w for w in reversed(message.words) if w not in _GLUE}
    # As typed for signs such as `%`, and with typos put right
    said = (message.plain, " ".join(message.words))

    matches = []
    # What a skill has to beat: small talk, and requests for a skill that is off or does not work here
    none = max(scores[NO_SKILL][0], _ENOUGH)
    usable_chat_intent: list[Match] = []
    unusable_floor = none
    for skill in skills:
        gated = skill.source == "builtin" and (now.chat_only or skill.name in _ALWAYS_GATED)
        asked = _CHAT_ASKS_FOR.get(skill.name) if gated else None
        matched_chat_intent = bool(asked and any(asked.search(text) for text in said))
        if asked and skill.name == "prompt-creator":  # also looks at where the prompt goes
            matched_chat_intent = message.wants_prompt
        if asked and skill.name != known_as and not matched_chat_intent:
            continue
        if skill.name == "show-it" and gated and skill.name != known_as and _is_code_to_write(message, now.chat_only):
            continue
        usable = (
            skill.enabled
            and skill.mode in ("any", "chat" if now.chat_only else "code")
            and (skill.name != "web-research" or now.web_enabled)
            and (skill.name != "chat-recall" or now.has_archives)
            and (skill.name != "write-for-me" or skill.source != "builtin" or _TO_SOMEBODY_RE.search(message.plain))
            and (skill.name != "ask-first" or skill.source != "builtin" or _ASK_FIRST_RE.search(message.plain))
        )
        match = _match_own_words(skill, stems) if usable and skill.source != "builtin" else Match(skill, 0.0)
        if not match.score:
            if skill.name not in scores:
                continue
            score, added = scores[skill.name]
            helped = sorted((p for p, v in added.items() if v > 0 and p in typed), key=lambda p: -added[p])
            match = Match(skill, score, [typed[p] for p in helped[:3]])
            if skill.name == known_as and not helped:
                match.reasons.append("a message like this")
        if usable and now.chat_only and skill.source == "builtin" and skill.name != "show-it" and matched_chat_intent:
            # Give a modest boost when the strict Chat intent pattern fired (fixes cross-mode & multilingual gaps)
            checked_text = f"{message.plain} {' '.join(message.words)}"
            if not (skill.name == "solve-steps" and re.search(r"\bcalculator\b", checked_text)) and not (
                skill.name == "compare-options"
                and re.search(r"\brecommend\b", checked_text)
                and not re.search(r"\b(?:or|vs|versus|compar\w*|better)\b", checked_text)
            ) and not (
                skill.name == "linux-help" and re.search(r"\b(?:poem|story|airport|flight|train|bus)\b", checked_text)
            ) and not (
                skill.name == "summarize" and re.search(r"\b(?:image|picture|photo)\b", checked_text)
            ):
                match.score = max(match.score, 0.0) + _CHAT_INTENT
                if not match.reasons:
                    match.reasons.append(skill.name.replace("-", " "))
                usable_chat_intent.append(match)
        _add_signals(match, message, now.chat_only)
        if skill.name == "show-it" and usable and skill.source == "builtin" and _ASKS_FOR_PICTURE.search(message.plain):
            match.score += _ASKED_FOR_PICTURE
            match.reasons.append("a picture")
        if not usable:
            unusable_floor = max(unusable_floor, match.score - _NOT_HERE)
        elif match.reasons:  # words like "what is this" alone say nothing
            matches.append(match)
    if not (now.chat_only and usable_chat_intent):
        none = unusable_floor
    return sorted((m for m in matches if m.score > none), key=lambda m: -m.score)


def _is_code_to_write(message: _Message, chat_only: bool) -> bool:
    """Tell whether the picture somebody asks for has to be programmed, instead of drawn in the answer.

    With a project open, a chart without values in the message takes them from the program.
    """
    said = message.plain
    if _DRAWN_BY_CODE_RE.search(said) or (not chat_only and (message.adds or message.edits)):
        return True
    if not _CHART_RE.search(said):
        return False
    if _IN_A_LANGUAGE_RE.search(said):
        return True
    return not chat_only and bool(_IN_THE_PROGRAM_RE.search(said) or not _OWN_VALUES_RE.search(said))


def _add_signals(match: Match, message: _Message, chat_only: bool) -> None:
    """Take into account what is not in single words: pasted errors, questions, several tasks."""
    name = match.skill.name
    if message.setup_failed and name == "fix-build":
        match.score += _SETUP_ERROR
        match.reasons.insert(0, "a setup error")
    elif message.failed and name == "debug-verify":
        match.score += _ERROR
        match.reasons.insert(0, "an error message")
    elif name == "many-tasks" and message.tasks >= 3 and not message.only_prompt:
        match.score += _SEVERAL_TASKS
        match.reasons.insert(0, f"{message.tasks} tasks")
    elif name == "many-tasks" and message.tasks < 2:
        match.score -= _ONE_TASK
    if message.wants_prompt and match.skill.source == "builtin":
        if name == "prompt-creator":
            match.score += _A_PROMPT
            match.reasons.insert(0, "a prompt")
        elif message.only_prompt:  # the tasks in it are for the model that gets the prompt
            match.score -= _A_PROMPT
    if not chat_only:
        plain = message.plain
        resolved = bool(_RESOLVED_RE.search(plain))
        contrast_bug = bool(_CONTRAST_BUG_RE.search(plain))
        has_db_schema = bool(_DB_SCHEMA_RE.search(plain)) and not _SHOWN_TABLE_RE.search(plain)
        if name == "security-check" and _LEAKED_RE.search(plain):
            match.score += _HARDLY + 1
        if name == "database" and _SQL_WANTED_RE.search(plain):
            match.score += _HARDLY
        if name == "new-project" and _NO_PAGE_RE.search(plain) and _NEW_THING_RE.search(plain):
            match.score += _HARDLY
        if _SEES_RE.search(plain) and name == "machine-learning":
            match.score += _HARDLY
        if name == "fix-tests" and _TESTS_ARE_FINE_RE.search(plain):
            match.score -= _HARDLY
        if message.edits and not (message.broken or message.happens or message.failed) and match.skill.group == "Fix":
            match.score -= 0 if re.search(r"\b(?:fix|correct|repair|solve)\b", plain) else _NOT_FROM_NOTHING
        if name in ("new-project", "build-feature") and _NEW_APP_RE.search(plain):
            match.score += _NOT_FROM_NOTHING if name == "new-project" else -_HARDLY
        if LEARNS_RE.search(plain) and name in ("fix-tests", "write-tests", "machine-learning"):
            match.score += _HARDLY / 2 if name == "machine-learning" else -_HARDLY  # "the test set"
        if _COMMIT_DELIVERABLE_RE.search(plain):
            if name == "commit-and-release":
                match.score += 4.5
                match.reasons.insert(0, "a commit message")
            elif match.skill.group == "Fix" or name == "small-change":
                match.score -= 1.5
        if _CONTAINERIZE_EXISTING_RE.search(plain):
            if name == "ship-it":
                match.score += 1.5
            elif name == "new-project":
                match.score -= 1.5
        if _VERIFY_SYNTAX_RE.search(plain) and name == "review-changes":
            match.score += 3.0
        if _EXPLICIT_PLAN_RE.search(plain) and name == "plan-task":
            match.score += 1.2
        if _WRONG_BEHAVIOR_RE.search(plain):
            if name == "wrong-result":
                match.score += 2.2
                match.reasons.insert(0, "unexpected behavior")
            elif name in ("repo-explore", "review-changes", "script-and-data"):
                match.score -= 0.8
        if message.happens and not message.adds:
            if match.skill.group == "Fix":
                match.score += _FIXES + (_SOMETHING_HAPPENS if name == "wrong-result" else 0)
            elif name in ("repo-explore", "write-tests", "migrate-code", "new-project", "build-feature"):
                match.score -= _FIXES
        if _IN_THE_DATABASE_RE.search(plain):
            match.score += _HARDLY / 2 * ((name == "database") - (name == "script-and-data"))
        if resolved and (match.skill.group == "Fix" or name == "small-change") and name != "review-changes":
            match.score -= 2.5
        if message.broken and not resolved:
            if match.skill.group == "Fix":
                match.score += _FIXES
            elif name in ("repo-explore", "plan-task", "build-feature", "new-project"):
                match.score -= _NOT_BROKEN
        if (message.adds or message.makes) and not contrast_bug:
            if match.skill.group in ("Build", "Data", "Ship") or name == "write-tests":
                match.score += _ADDS_SOMETHING if message.adds else _MAKES_SOMETHING
                if name == "build-feature":
                    match.score += -0.5 if has_db_schema else _A_FEATURE
                elif name == "database" and has_db_schema:
                    match.score += _A_FEATURE + 1.0
            elif name in ("repo-explore", "plan-task"):
                match.score -= _NOT_TALK
        elif contrast_bug:
            if name == "build-feature":
                match.score -= _A_FEATURE + 1.5
            elif name in ("debug-verify", "wrong-result"):
                match.score += 1.5
        only_looks = name in ("repo-explore", "review-changes") or (name == "plan-task" and "plan" not in message.words)
        if message.edits and not message.leave_alone and only_looks and match.skill.source == "builtin":
            match.score -= _NOT_ONLY_LOOK
        if message.renames and not has_db_schema and name == "safe-edit":
            match.score += _RENAMES
        if message.edits and name in FROM_NOTHING:
            match.score -= _NOT_FROM_NOTHING
        if (name == "web-and-games" and _NO_PAGE_RE.search(plain)) or (
            name == "college-program" and (_NO_PAGE_RE.search(plain) or _WEB_STACK_RE.search(plain))
        ):
            match.score -= _ANOTHER_KIND
        elif (name == "web-and-games" and _FRAMEWORK_RE.search(plain)) or (
            name == "dependencies" and match.skill.source == "builtin" and not _PACKAGES_RE.search(plain)
        ):
            match.score -= _HARDLY
        if name == "write-docs" and has_db_schema and (message.adds or message.makes):
            match.score -= _HARDLY  # "a comments table"
    if message.leave_alone:
        if match.skill.changes:
            match.score -= _NEVER
        elif name == "repo-explore":
            match.score += _ONLY_LOOK
            match.reasons.append("only an explanation")
    elif message.asks and not message.failed and match.skill.source == "builtin":
        if name == "repo-explore" and message.about_project:
            match.reasons = match.reasons or ["a question about the project"]
        elif name == "repo-explore":
            match.score -= _GENERAL_QUESTION
        elif match.skill.changes:
            match.score -= _GENERAL_QUESTION if message.in_general else _QUESTION
