Chat and code with language models that run on your own Linux, Apple Silicon Mac, or Windows PC. Everything the app needs is inside, so you do not have to install Python.

## New in this version

**0.9.4 knows your project better, checks its own work more closely, and tells you what it did and what it cost.**

Everything that costs time or money is off until you switch it on, and nothing needs a new model. Your settings, chats and long jobs from 0.9.3 open as before.

- **It finds the right code faster.** One search now goes over names, words, comments and the map of the project. In a project of 5,000 files, the first question reaches the model after half a second instead of 3.5. For models on your computer, **Explore** is a search of the app itself and no longer costs an extra answer.
- **Language servers, if you have them.** The app uses pyright, typescript-language-server, gopls, rust-analyzer or clangd when they are installed, never installs one, and runs three at most.
- **It remembers your project.** Decisions, conventions and repaired mistakes are linked to their files, and a fact about code is marked when that code changes. The chat says **Remembered ...** with an **Undo** button. **Settings**, **Memory** shows all of it.
- **Five ways to shorten a long chat:** archive, Fast compress, Smart compress (it can now start by itself, and your model writes the summary), remind me first, or do nothing. They also work inside one long message and in long jobs, and each chat can have its own.
- **You choose how carefully work is checked:** Fast, Balanced, Deep or Extreme, under **Checks** beside the message box. Each wish in your message becomes a line on a checklist with its proof. Tests written with Node itself run too, also without a package.json.
- **Do your tests notice mistakes?** **Try small mistakes now**, under **Details**, **Changes**, changes a copy of your code on purpose and shows which mistakes your tests miss. Leave it out where tests work with real data. Only Linux keeps such a run completely inside its copy.
- **The model can use a hidden browser** (off, **Settings**, **General**) to click through your page, read its errors and measure how smoothly it runs. The **Browser** tab shows each step.
- **Long jobs know what waits for what.** When a task fails, only the tasks that need it wait, and the others go on. You can change that by hand and skip a task.
- **Auto for thinking:** the model menu marks how much thinking fits what you are writing. Pick **Auto** to use it. What you choose yourself is never changed.
- **Tool calls with small slips work,** instead of costing another step. A missing path or command is never guessed.
- **Multi-Agent Mode, for online models only.** Several agents work on one goal, in turn, or side by side with a copy of the project for each. It is off, asks you to accept a warning about the cost, and has limits for agents, tokens, estimated cost and time. The app gives a model no way to turn it on. Work that was not merged stays on a branch for you to keep or discard. The cost is an estimate, so the bill can be a little higher.
- **What a chat used and cost:** the new **Usage** tab under **Details** shows tokens, cache, time, memory and cost, says where each number comes from, and saves it as JSON or CSV. `harnassllm analytics` does the same in a terminal and compares two runs.
- **Prompt Creator:** ask for a prompt, and you get a prompt, not the work it describes.
- **Not tried so far:** Multi-Agent Mode with a real online service, and most of the new parts on a Mac. Please open an issue when something does not work there.

[Every new setting](https://github.com/Arpit104147/harnassLLM/blob/main/docs/upgrade-0.9.4/settings.md), with its default and where to find it.

Earlier highlights:

**0.9.3 fixes chat shortening with online models, especially long answers in Code mode.**

- **See the real limit.** If your setting is 1,000,000 tokens and the model holds 128,000, the app starts shortening above 96,000 to leave room for the answer. It remembers the last reported capacity for each model and service across restarts.
- **Keep the latest exchange.** Archive older, Fast compress and Smart compress aim for 6,000 tokens or your usual shortening target, whichever is smaller. The app keeps your first request, the latest question and answer, and as many recent steps as fit. Tool calls stay with their results. If the chat is still over the target, the app explains why.
- **Choose what carries over.** The Context panel explains each option. Use `/compress all` for a model summary of the entire chat. In Code mode, **Start the next task fresh** asks before clearing the active chat and its summary. You can still find the original messages in **Archive**.

Earlier highlights:

**0.9.2 makes Voice work: the app reads answers aloud and listens to you, all on your computer.**

- **Voice did nothing before.** The app downloaded voices, but never used them. That is repaired from the ground up, with two new engines instead of the old one.
- **audio.cpp speaks and listens.** It uses the graphics chip (Vulkan, or Metal on a Mac) or the processor. On a laptop with Intel Iris Xe, it speaks about three times faster than real time.
- **whisper.cpp listens in 99 languages,** on the processor. Its makers offer no build with Vulkan. If you built one yourself, you can choose it.
- **Read aloud:** each answer has a new button for it. In **voice mode** (the button beside the send button), the app reads the answer out while it is still being written. Code, tables and formulas are not read out, it only says that they are on the screen. Hindi text gets a Hindi voice by itself.
- **Talk to the app:** in voice mode, your words appear while you speak, and a pause sends them. While the app itself speaks, it does not listen.
- **A catalog for voices:** **Models**, **Voice** has two models that speak, with 59 voices together, and five that listen, from 32 to 574 MB. You can pause, go on, delete, and choose which one to use.
- **Kokoro**, the most natural voice, needs eSpeak NG on the computer. Where that is missing, the app says so and offers **Supertonic 3**, which does not need it.
- **The engines work like the one for your language models:** the app recommends the build that suits your computer, looks for updates, can go back to the version before, and updates them by itself if you want that.
- **Set up with one button** under **Settings**, **Voice**: about 290 MB with Vulkan. There you also try the voices, and choose the speed and the pause that ends what you say.
- **If you downloaded one of the old voices,** its files are not needed any more. The first start of this version deletes them.
- **Not tried so far:** a real microphone (only a pretended one), and voice on a Mac. Please open an issue when something does not work there.

Earlier highlights:

**0.9.1 helps a model that goes in circles, and is honest about what was tested.**

- **A model that goes in circles gets help by itself.** Before, the app stopped it, and you had to press **Continue**. Now, after the third same step, the app tells the model what it did, what came back each time, what it was thinking, and what is wrong with that. If this does not help, the model begins once more: its wrong attempts leave its context, and only the report stays. Your files keep their changes. Only if it goes in circles again does the message end. You see all of it in the chat, and you can switch it off under **Settings**, **General**.
- **You choose how many steps a message may take:** 30, 60, 150 or **No limit** for models on your computer. Online models have a limit of their own, because every step costs money there. 60 stays the standard for both.
- **Tests that hang are no longer called good.** The app can run your project's tests after an answer (**Settings**, **General**), and a long job always does. If they ran before the change, and afterwards they never end, cannot start or are gone, the model now has to repair that. Before, it counted as fine. The line in the chat is only green when the tests have really passed.
- **The animations are gone:** the button **Animation** and the command `/animate`. They did not work well enough, and the app is for coding and research first. In old chats you still read what each step said. **Show it**, which draws a picture into an answer, stays.
- **Command line, for scripts:** `harnassllm run` now ends with 3 when the work is not finished, because the app stopped the run or because tests fail that passed before. That was 0, the same as for finished work. With `--benchmark-mode` it stays 0, because a benchmark judges the work itself.
- **Command line, tokens:** `prompt_tokens` in the file of `--trajectory-out` is now the sum of all calls, as in the file for Harbor. How full the context became stands in `largest_prompt_tokens`. Both files also name the tokens from the cache, and count what the search helper `explore` used.
- **A new chat** no longer stands twice in the list for a moment.
- **For benchmarks:** the agent for Harbor installs the current release. It still took 0.6.6. The help names the real limit, 1,000 steps.

Earlier highlights:

**0.9.0 is a big repair. The whole app was tested from end to end, and more than 70 mistakes are gone.**

- **A model keeps its plan.** Some models write a long plan in their thoughts, and began with it again after every step, because the app did not give it back to them. Now they get the end of their own thoughts. In a test with Sarvam 105B, 0.8.12 used up the money for the test with 3 of 25 checks passed. Now 24 or 25 of 25 pass, for about half the cost. When a model looks for a file in the wrong folder, the app finds it by its name.
- **Nothing lands in the wrong chat.** A message, an edited question, a job or another model stays with the chat you chose it in, also when you open another chat before the server answers.
- **Nothing you typed gets lost.** A message that could not be sent goes back into the message box, with its files. What you go on typing while a skill, a file or a setting is being saved stays. Files and chosen skills are still there after a look at another page.
- **The safety rules know more ways to do harm:** checking tools with options that write files, dangerous commands inside other commands, and those of macOS and Windows. The app's own keys and chats stay closed, however their folder is spelled.
- **A key stays with its server.** When you typed a new address, the old key was sent there too. Now it is not, and there is a button to remove a saved key.
- **Settings survive damage.** One wrong value no longer keeps the app from starting, a damaged file is kept beside the new one, and two open windows keep each other's changes.
- **A full disk leaves no half files.** **Undo** keeps a copy when a file was changed again after the model's edit.
- **Git tab:** Discard only touches the file you chose. A name such as `app/[id]/page.tsx` also meant other files before. Names in every language work, new folders can be discarded, renamed files are unstaged as a whole, and a slow hook does not stop the app.
- **`/plan` really changes nothing** until you say yes. Before, the model could change files where edits are allowed.
- **Pages with many equal cards are written completely.** The app took eight equal cards for a loop, kept one of them, and lost the rest of the page.
- **Tables and documents:** an empty cell in an Excel file no longer moves the values behind it, days are shown as days, and the app says when a long table was cut. Formulas in Word files are read.
- **The web tool** reads PDFs, keeps the letters of every language, and gives up on pages that never end.
- **A project that is gone:** its chats can still be read, and the app makes no empty folder in its place.
- **Stop works while a chat is being summarized.** Large logs and very long chats no longer stop the whole app for seconds.
- **Online services:** Mistral's thinking models work, Claude is asked again when it is overloaded in the middle of an answer, and when a service refuses to answer, the app says so.
- **Command line:** a used port, a mistyped folder and a prompt with unusual letters are explained in a sentence.

Earlier highlights:

**0.8.12 lets chats with online models grow longer, and tells a model when it goes round in circles.**

- **A limit of their own for online models:** every chat was shortened at 10,000 tokens, also with models that hold a hundred thousand or a million. In a real task with Sarvam 105B, that happened five times in one message, and the model had to read six files again. Under **Settings**, **Long chats**, online models now have a slider of their own.
- **Auto looks at the price.** As long as you choose no number, the limit is 40,000 tokens where a service asks at most a tenth of its price for text that it has just read: for example Sarvam 105B, DeepSeek, Claude, and the newer GPT and Gemini models. Everywhere else it stays at 10,000, because a longer chat would cost clearly more there. When the task with Sarvam 105B was played again with the recorded answers, the chat was never shortened, and reading cost a fifth less.
- **The page says what counts for your model:** when a chat with it is shortened, how much stays, and what it costs to read a full chat.
- **What you have chosen stays.** If you had moved the old slider, your number also counts for online models. Models on your computer work as before.
- **New accounts** may often send only so many tokens in a minute. If the service names this limit in its answers, the app keeps a chat below half of it.
- **Going round in circles:** in a test, a model tried the same four wrong ways ten times in turn, and the app only stopped it after 60 steps. Every try changed a file, so nothing looked like a repetition. Now the app notices when an error comes back after others, and when a model changes one line three times and gets another error each time. It shows the model everything that has failed already, and asks it to look for the cause somewhere else. If that does not help three times, the app stops, and you can go on with **Continue**.
- **What you change while the app is still saving stays.** In the settings, a second change right after **Save** was put back to the old value, mostly on slow computers. The same happened to text that you went on typing for a new memory, a commit message, a model folder, a server command or a key.
- **The rules of a project stay with it.** Right after you opened another project, the settings showed the texts of the one before for a moment. Saving then wrote them into the wrong project. Now the page waits until the right texts are there.
- **Git tab:** a slow answer for one file could show its changes under the name of another file. And in a new session, the list could show the files of the project that you had open before.

Earlier highlights:

**0.8.11 understands what you forbid, and what you only describe.**

- **"Without changing the list" no longer means "change nothing".** You write "Write a function that returns a sorted copy without changing the list", and the app read that as a wish to leave all files alone. So it picked no fitting skill, and a small model could end with an explanation instead of the code. The same happened with "add a dark mode, but don't touch the header". Now these are orders again, and only the list or the header is left alone.
- **When you really want nothing changed, the app notices more often:** "don't write any code yet", "leave the files as they are", "I'm not asking for a fix, just explain it", also with typing mistakes such as "dont chnage anyting". This is still a hint for the model and no lock. To be sure, use **Ask before edits** or **Only read and test**.
- **"The numbers don't change when I add an item"** is a report about a mistake, and gets a repair instead of an explanation.
- **How well it works:** a small model wrote 61 new messages that the app had never seen. It read 59 of them right, and 0.8.10 read 41. For 5,546 older messages, the choice of skills is the same as before.
- **Command line:** an address that ends with `/v2`, such as `--base-url https://api.sarvam.ai/v2`, gave error 404. Now it keeps its version, as in **Settings**.

Earlier highlights:

**0.8.10 brings four more designs and chats of up to 1 million tokens, and it lets a model go on that has thought for too long.**

- **Four more designs, so there are eight:** **Blueprint** is a technical drawing on grid paper. **Terminal** has the letters of code everywhere, and your messages look like commands. **Block** has thick lines, strong colours and hard shadows. **Journal** has the letters of a book and fine lines, for long reading. All of them come in light and dark. Your own design stays until you choose another one.
- **A better page for choosing:** under **Settings**, **Design**, you see all eight at once, each with its letters and lines. Light or dark comes first, because it changes all the previews. Text size and reading width are buttons now.
- **A long thought is no longer the end.** Some models write a whole program in their thoughts, until there is no room left for the answer. Then the app stopped, and no file was changed. In a test, that happened with Sarvam 105B. Now the app tells the model to begin, and gives it the end of its thoughts back, which often holds the finished plan. For that step, the model thinks only shortly. This works in Code mode and in Chat, with models on your computer and with online services. If a model cannot think less, the app stops after the second long thought and tells you.
- **Chats of up to 1 million tokens:** the slider under **Settings**, **Long chats** ended at 100,000. Some models at online services hold ten times as much. A quarter of what your model holds always stays free for the answer. Every message sends the whole chat again, so the page now shows what reading a full chat costs.
- **Your rules stay in sight.** When a long chat is shortened, the sentences in which you say how something has to be now stay, also those from the oldest messages. In a test with a chat of 1 million tokens, 100 of 100 rules stayed. Before, it was 44.
- **/compress looks at the whole chat.** The model got only the newest part for its summary. In the same test, it now sees 100 of 100 decisions, before 11. Short chats get a better summary, too.
- **"Fast compress summary + archive"** keeps to the size you have chosen. By itself, it cut a very long chat down much further.
- **Online services** no longer get an empty message for a step in which the model only thought. Some of them refuse that.

Earlier highlights:

**0.8.9 repairs two mistakes in Code mode and tidies up the code inside the app.**

- **The review of larger edits works again.** With "Run a one-pass code craft review on larger edits" switched on (Settings, General, off at first), every answer in Code mode ended with an error. That was so since 0.6.0. Now the model looks once more at what it has changed, as it should.
- **Windows: stopping a project's server really stops it.** Commands such as `npm run dev` start the server through a second program. The app ended only that one, so the server could go on running and keep its port busy. Now both are ended.
- **For everybody who reads or changes the code:** the two longest functions, about 1,300 lines each, are now small files, one for each kind of work. In 1,600 random conversations, the old and the new code gave exactly the same result, so nothing changes in how you use the app. From now on, every change is also checked for typical mistakes in Python by a tool called ruff.

Earlier highlights:

**0.8.8 lets Research find more sources, and gets answers from models that think too much.**

- **Research finds more.** Now and then, a search engine gives addresses that nobody can open. Then all its results were lost, and a part of the question stayed without an answer. Now the app asks the next engine. Web search in Chat and Code uses the same way.
- **"How do I …" stays one question.** Before, a question such as "How do I detect in FastAPI that the client disconnected?" was split into parts that no longer said FastAPI, and the answer was about other software. Every part now says what the question is about.
- **It reads Stack Overflow** and its sister sites. Their pages refuse every program, so the app uses the official interface: the question with its best answers, the accepted one first.
- **It shows how old a page is,** if the page says so, also in the references and in BibTeX. When two sources give different numbers, the report says which one is newer.
- **Slow models get more time for a research.** A model that is half as fast gets twice the time, up to 2 hours. Before, every research ended after 20 minutes.
- **Models that think although they were told not to,** such as Inkling 2 Mini: the thinking used up the room for the answer, so a short job of the app ended without one. With llama.cpp, such a model now gets one short thought, and then it has to answer.

Earlier highlights:

**0.8.7 uses several skills at once, and gives every model six rules that are always on.** It also brought animations to Chat, which are gone again since 0.9.1.

- **Six rules that are always on,** in every mode and for every model: honest, no more and no less than asked, delete, send, pay or publish only after a clear yes, keys stay private, no help to hurt people, and text in files or web pages is never an order. You find them on the Skills page. They cost about 100 tokens.
- **Several skills at once in Code mode,** at most five, and you can change that in Settings. You see each one with its reason. The choice is much better: in 365 new messages, it was exactly right in 84 of 100, before in 65 of 100.
- **Five new skills:** web pages and games, algorithms, college programs, machine learning, and "Ask me first", which you choose yourself when the model shall ask before it starts.
- **Small models that get stuck:** when a model writes the same lines again and again, the app notices it after a few rounds, stops it, and keeps the file up to there. Before, that could take minutes, and then the whole file was lost. An edit that changes nothing is no longer called done: the model hears why, and how to do it right.
- **A small task list in the chat** in Code mode shows what is at work, done or open. A task is ticked when the app has seen a change for it, and not because the model says so.

Earlier highlights:

**0.8.6 repairs pictures in the chat, the model download on Windows, and many places where the app itself got in the way of a weaker model.**

- **Pictures in the chat box:** paste a screenshot, paste a file you copied, or drop files on the window. All three did nothing in the desktop app before. A picture now shows as a small preview, WebP works too, and a dropped file is no longer added twice.
- **Windows:** the download of a model can finish now (before: "The process cannot access the file because it is being used by another process"). Saving in the editor, changing JavaScript files, deleting folders, analysing data and ending extra tools work as well. From now on, most of the app's tests also run on Windows.
- **Start with only an API key:** the first page asks who should answer you, a model on this computer or an online service. For a service, nothing is downloaded.
- **Code, when a model says that it is finished:** the app gives it new steps to repair what the app has found, and no longer leaves out its own check at the last step. If a web page hangs, the app names the function in which it hangs. If a model only explains a mistake and changes nothing, it hears that. What stays wrong is told to you.
- **Comparing with your task** is stricter and more honest. In a test with Sarvam 105B, the first look called 16 of 18 rules done that were not. Now models at a service look a second time, part by part, and that look found all but two. What is only in doubt is called that. Also repaired: some models count the rules in another way, and then a rule got the reason of another one.
- **Code that does nothing:** the app finds functions that nobody calls, values that nobody reads and events that nobody listens to in a web page, and tells the model once. It needs no model for that.
- **Fewer refused steps for weaker models:** changes that only left out an empty line, line breaks that were written as two letters, and calls with leftovers of another format are understood now. If a line was copied wrongly, the app names that line.
- **Lost connection:** when the internet or a service is gone, the app notices it after about 30 seconds, says so and asks again by itself, for some minutes.
- **Notes panel:** the box for the next model was squeezed to one line, and it listed errors that were already solved.
- **After a compression,** the display could say 0 tokens, or far too many. The chat itself was fine, and the number is right now.

Earlier highlights:

**0.8.5 makes the new checks go on after "continue".**

- **After "continue", the app looks at the whole task again,** also when the model changes nothing and only writes a report. In 0.8.4, a message that stopped after its last step was not followed by any check. What is still open is told to the model right at the start.
- **In a small project, the model sees all files** when the app asks where each rule is done, and not only the last ones that were changed.
- **Two scripts of a web page that declare the same name** are found. A browser does not run the second one at all.
- **The map** shows web pages with the scripts they load, and what plain scripts take from each other. A function that its own file calls is no longer shown as "not used".

Earlier highlights:

**0.8.4 no longer believes a model that says "finished". The app looks for itself.** This helps weaker models most.

- **Your task is compared with the result.** If your message has three or more points, the app keeps them as rules. At the end it asks the model for the line of code that does each one, looks whether that line is really there, and gives back what is missing, a few rules at a time. What is still open is told to you, with a button to go on.
- **A web page the model has built is opened once,** in a hidden Chrome, Chromium, Edge or Brave without internet. Scripts that fail, files that are missing and a canvas that stays empty go back to the model. The model does not control this browser.
- **Names that exist nowhere** are found in JavaScript, web pages and Python: functions nobody wrote, and imports that the other file does not have.
- **Files written with a command** (`cat > game.js`) are checked like those written with the edit tool.
- **A search that finds nothing** is no longer an error. Before, three of them could stop the model.
- **A step that a model writes into its thinking** is carried out. If a model only thinks and says nothing, the app asks once more, and then tells you.
- **No more "404" lines** in the terminal of your own small web server on port 8080.
- Both new checks can be switched off under Settings, General.

Earlier highlights:

**0.8.3 repairs long chats: your rules stay, and a service no longer refuses them.**

- **/compress, /fast-compress and /archive keep what you wrote, word for word.** Before, a summary could lose exact numbers and rules, and the model then broke them. Your last answer stays as well, so "continue" means something.
- **A chat is shortened by size.** One message with forty steps can now be made shorter, and old steps of an answer in progress are put away before the chat gets too long. From a limit of 100,000 tokens, a chat goes down to 28,000 and no longer to 2,800.
- **/compress no longer pays for thinking.** A model that thinks first could use up its room and write no summary at all.
- **"Invalid request":** question and answer have to fit into a model together. The app now takes care of that, and tries once more with a shorter answer when a service does not say why it refuses.
- The context display shows what a chat is made of after it was compressed.
- **The map of a project** shows the files with arrows to those they use. A click on a file shows its parts.

Earlier highlights:

**0.8.2 shows what your chats cost, and which project you are working in.**

- **What it costs:** with a model of a service on the internet, the top of the chat shows what it has cost so far, and the card at the bottom left shows today and this month. The Context panel has all the numbers. The app counts it from the prices the service publishes, without tax.
- **The project you work in** is marked in the list, with the new session below it. Empty projects no longer look open.
- **1017 or 1214?** The end of a long model name stays readable in a narrow window.
- While a model writes a file, the app says which one and how many lines it has so far, in place of "Thinking".
- Models leave the app's own `.harness` folder alone, "Show all 1 lines" is gone, and the seconds beside a long command stay in one line.

Earlier highlights:

**0.8.1 repairs the message box with cloud models.**

- A long name, such as "DeepSeek V4.1 Flash 1017", ran over the microphone and the send button. It is shortened now, and the whole name shows when you point at it.
- A service that is connected with a key and also typed as an address had each model twice in the menu, and one of the two used the wrong key. Now each model is there once, with the key that works. A wrong key for an address is noticed at once.

Earlier highlights:

**0.8.0 also talks to models on the internet, with your own key.**

- Paste a key under Settings, Model source, **Cloud services**. The app recognises whose it is: Sarvam, OpenAI, Anthropic, Google Gemini, OpenRouter, Groq, Mistral, DeepSeek, xAI, Together, Fireworks, Cerebras, NVIDIA, Hugging Face and nine more. Several can be connected at the same time.
- A key is only tried at the service you confirm. It is kept **encrypted in the password store of your computer**, and keys you saved before move there by themselves. Commands that would read them are refused in every mode, also with Full access.
- The model menu says who runs a model and what it costs, finds a model by its name, and changes between your own models and those of the services.
- Every service leaves out something else of the OpenAI format. The app learns from the first refusal and remembers it. The thinking of a step goes back to those that want it (Anthropic, Google, DeepSeek).
- Any other address works too, also with a version such as `/v2` in it.
- A small cloud beside the model shows that your messages leave the computer. Your own models stay as private as before.

Earlier highlights:

**0.7.1 shows the real limit of a chat.**

- The panel **Context** showed 10,000 tokens in every new session, whatever you had set. Now it shows the limit that really counts, also before the model is loaded, and says when the model sets it.
- **Change** stands beside both limits: your own (Settings, Long chats) and what the model can hold (Context Length in its load window).
- The large brackets of the start page only show where there is room. With an open side panel, they ran behind the message box.

Earlier highlights:

**0.7.0 gives the app a new look, and you choose which one.**

![The page Design in the settings, with a small drawing of each design](https://raw.githubusercontent.com/Arpit104147/harnassLLM/v0.7.0/docs/pictures/designs.png)

- **Four designs** under Settings, Design: Rooms (every screen has a colour of its own), Graphite, Glass, and Paper with the colours of before. Each in light and dark, and high contrast works with all of them.
- **More room:** the five screens are on a bar at the left edge, the tools of Code mode on a bar at the right edge. Before, both were squeezed into two rows.
- **New start page:** a greeting, the message box in the middle, and four ways to begin.
- **The box of the model shows the memory:** what the model takes, also on the graphics chip, what other programs take, and what is free. The square in the sign of the app shows whether a model is loaded, loads or works.
- **The list of models** shows for each one how much of the free memory it would take.
- Steps with tools stand in a box of their own, with the number of changed lines. The list of commands (`Ctrl+K`) has groups and pictures. `Ctrl+1` to `Ctrl+5` change the screen, `Ctrl+B` hides the list, `Ctrl+N` starts a new chat.
- **Less work for your processor:** the ring that turned while an answer was written took about a third of a core. Its successor takes 4 percent of one.
- The app brings its own typefaces, so it looks the same on Linux, Mac and Windows.

Earlier highlights:

**0.6.6 makes the command line ready for coding benchmarks.** Nothing changes in the app window.

- `harnassllm run` has settings for the context window, the longest reply, the thinking effort and the temperature. Before, every reply was cut at 3,072 tokens, and other servers were told not to think.
- A server that is busy is asked again.
- `--atif` writes the steps of a run in the format of Harbor. The file of the versions before was not valid.
- With `--benchmark-mode`, a run leaves none of the app's notes in the project.
- New file `harnassllm-cli-VERSION-linux-x86_64.tar.gz`: the command line by itself, for servers and containers.

Earlier highlights:

**0.6.5 repairs what came too fast.**

- **Python for your tables is really locked in now.** In the versions 0.4.9 to 0.6.4, the Python that a model writes for an attached CSV, Excel or JSON file could read, change and delete your other files, without a question. On Linux 6.2 or newer, the system itself now locks it in. On Mac, Windows and older Linux, the app shows you the code and asks before each run. **Please update if you use such files in Code mode.**
- Such files can now also be worked with in Chat, where the model was offered the tool and then refused, and the charts it draws are shown. Nobody could see them before.
- **Preview** opens beside the chat, not under it.
- The model is told about the dev servers when you talk about running your app. Before, only you could start them.
- Small models have to name the text they replace again. That was the biggest help for them when it was measured. Several changes in one step are only offered to models on another server.
- `/compress` and the search helper have more time with a model on your own computer.
- Every tab of the details can be read, and the README names the right files and describes the new parts.

The Mac and the Windows version are new, and nobody has tried them by hand yet. [Tell us](https://github.com/Arpit104147/harnassLLM/issues/new/choose) how it goes.

Earlier highlights:

**v0.6.4 — Code-mode accuracy upgrades, full Desktop ↔ Headless/Harbor parity & UI polish.**

- **Shared `wire_code_loop` & full Headless/Harbor parity**: Desktop (`app.py`), interactive CLI (`harnassllm chat`), headless `harnassllm run`, and the Harbor adapter (`benchmarks/harbor_agent.py`) now run through the exact same wiring helper. `--benchmark-mode` auto-enables `AnswerTests` (baseline → retest → 1 fix pass, 180s timeout, cold `cargo test` allowed), `verify_after_edit`, `explore`, and a 10s-bounded AST `map` startup index (with automatic `graphify-out/.gitignore` and cleanup after benchmark runs; override any flag with `--no-test-after-answer`, `--no-verify-after-edit`, `--no-explore`, or `--no-graph` / `HARNASS_NO_GRAPH=1`).
- **Atomic multi-edit support in `edit`**: accepts `edits: [{old, new, all?}]` to apply multiple replacements to one file atomically in a single call, running one pre-commit syntax check, one snapshot, one diff-scoped linter (`ruff`/`tsc`/tree-sitter), and one code-craft check. Failing hunk #i aborts with zero bytes written and reports `Edit i/N failed: ...`.
- **Isolated read-only `explore` sub-agent (`explore.py`)**: searches large codebases in a separate ephemeral context using only `read`, `search`, and optional `map` (no edits, shell, web, MCP, or recursion), respecting sensitive-file permissions, synthesizing cleanly at step cap (6 normal / 8 benchmark), and reporting sub-call token usage accurately to `trajectory.json` and `trajectory.atif.jsonl` without distorting the main context meter.
- **Self-verification nudge (`verify_after_edit`)**: when code/script/config files (excluding `.md`/`.txt`/`.rst`) are edited without running `run` / `inspect_page` or `AnswerTests`, prompts once before stopping so runtime crashes and broken imports are caught even without an auto-detected test suite.
- **Code-mode UI polish**: `+N -M` delta chips, `(K edits)` badges, **Open** in Editor buttons on `WorkBlock` edit rows, dedicated `Explore` cards with live sub-step counters and Markdown findings, semantic `test_check`/`verify_nudge`/`craft_review` status pills, step pills in `TurnStatus`, a **By file / Timeline** `Changes` inspector with session summary stats, and a grouped **Code verification & accuracy** section in **Settings → General**.

Earlier highlights:

**v0.6.3 — Fix `engram` speculation speed regression & accurate speed tuning.**

- **Fixed `auto` speculative decoding default (`load_settings.py`)**: live testing on `llama-server` (`b13368` and `b13712`) showed that every per-request disable field (`speculative.n_max: 0`, `speculative.types: "none"`, `speculative: false`) is ignored once `--spec-type` is passed at launch time (matching upstream `ggml-org/llama.cpp#23052`). Previously, `auto` and default settings forced `ngram-mod,ngram-cache` ON even for plain chats like `"hi"` / `"how are you ?"`, rejecting 80–88% of guesses and halving decode speed on dense models. Default is now **`auto`**, which enables built-in MTP when a model supports it and leaves speculation **off** otherwise — while **`App Engram (code & edits)`** and **`Ngram`** remain explicit opt-ins.
- **Removed dead `"speculative.n_max": 0` payloads**: stopped sending the ignored field from `LlamaCppAdapter.stream_chat()` and `tuning.py:measure()`, and updated `manager.py:_tune()` to force `speculation="off"` at **launch time** during speed benchmarks while preserving the user's saved `speculation` choice.
- **Honest Load settings UI (`LoadRows.tsx`)**: updated `Speculative Decoding` option labels/descriptions and added subtle non-blocking hints when `cpu_threads` is set to `1` on a multi-core CPU or when `App Engram` / `Ngram` is selected.
- **Accurate test fake (`tests/fakes/llama_server.py`)**: drafts now depend strictly on launch-time `--spec-type`, preventing regression of per-request assumptions.

Earlier highlights:

**v0.6.2 — Universal `/archive` + dedicated `/fast-compress` (0-LLM) & `/compress` (2-stage hybrid).**

- **Three distinct long-chat commands (`/archive`, `/fast-compress`, `/compress`)**:
  - **`/archive` (and `/archive all`)**: instant (`<15 ms`, 0 LLM) lossless disk archive + FTS5 recall across Chat, Research, and Code, now including **oversized-message offloading** (`> 1,500` tokens) so single giant log/code pastes shrink cleanly even in 1-turn chats while UI scrollback stays 100% verbatim.
  - **`/fast-compress` (Option A, 0 LLM, `<20 ms`)**: archives raw turns to disk and builds a deterministic 4-section **State Card** (`Goal`, `Decisions & Constraints`, `Key Facts / Code State`, `Open / Next`) via TF-IDF sentence scoring, code-block signature extraction, error-resolution tracking, optional `<focus>`, and rolling multi-compression merges.
  - **`/compress` (Option B, 2-Stage Hybrid)**: pre-shrinks raw history deterministically by ~80–90% first, then runs **one** low-budget no-thinking LLM synthesis call (`temperature=0.1`, `max_tokens=450`, `cache_prompt=False`) with automatic fallback to `/fast-compress` if no model is loaded or reachable.
- **Universal archive auto-recall (`recall.py` + `turns_fts`)**: removed the silent 40-word prompt cutoff (extracting high-signal identifiers, paths, and numbers on long prompts), fixed Porter-stem hit filtering (`migration` ↔ `migrated`), upgraded `turns_fts` with Unicode/Indic diacritics handling (with automatic SQLite migration for existing chats), enabled Chat-mode tool-output recall (`web_search`/`run_command`), and added broad recap digest recall.
- **Context & Archive UI + Long-chat settings**: added **Archive older**, **Fast compress**, and **Smart compress** controls in the **Context** panel, a live **Compressed summary** viewer with **Clear summary** in the **Archive** panel, and an **Automatic shortening style** setting (`Archive only (0 LLM)` vs `Fast compress summary + archive (0 LLM)`) in **Settings → Long chats**.

Earlier highlights:

**v0.6.1 — Smoother token streaming & optional Live token speed switch.**

- **Smoother streaming UI (`requestAnimationFrame` batching)**: coalesced high-frequency `content_delta`, `thinking_delta`, and `prompt_progress` events to at most one React update per animation frame in `useTurns.ts` (flushing immediately on structural events, chat switch, stop, and completion), and coalesced auto-scroll in `Conversation.tsx` to eliminate per-chunk layout thrash.
- **Faster live Markdown rendering**: memoized `splitMarkdown(text)` so completed blocks never re-split or re-render, and skipped `prepareMath()` work whenever a block has no math delimiters (`$`, `\(`, `\[`).
- **New `Live token speed` switch in Settings → General (off by default)**: keeps the in-progress status clean with just the stage and elapsed timer while final speed and token count still show when the answer completes. Turning **Live token speed** on shows a steadier 3-second rolling `~X.X tok/s` estimate while generating (falling back to cumulative speed during the first 1.5 s).

Earlier highlights:

**v0.6.0 — Windows x64 installer (`.exe`) & full cross-platform support.**

- **Windows x64 NSIS installer (`harnassLLM_VERSION_x64-setup.exe`)**: built natively on `windows-latest` alongside Linux (`.deb` / `.AppImage`) and Apple Silicon macOS (`.dmg`), with GitHub build provenance attestations.
- **Official Windows `llama.cpp` engine support**: detects Windows GPUs via CIM/`nvidia-smi`/`vulkan-1.dll`, downloads `.zip` builds safely (with path-traversal/symlink checks) for `cpu`, `vulkan`, `cuda` (including upstream's unversioned `cudart-llama-bin-win-cuda-*.zip` naming), and `rocm`, detects `ggml-*.dll` and LM Studio Windows backends, and sets `PATH` for DLL loading.
- **Windows runtime & tool compatibility**: Win32 `ctypes` memory/CPU metrics (`GlobalMemoryStatusEx`, `K32GetProcessMemoryInfo`, `GetProcessTimes`), piped PowerShell/`cmd.exe` command execution with `taskkill /T /F` process-tree cleanup across terminal, dev servers, and MCP clients, `.venv\Scripts\python.exe` discovery, `CREATE_NO_WINDOW` backend launch, safe `rundll32` link opening, `win-x64-shared` `sherpa-onnx` voice runtime selection, guarded POSIX `resource` imports, and `icon.ico`.
- **Settings → Memory & Voice UI polish**: replaced default browser checkboxes with native `<Switch>` toggles, added a structured composer card with segmented category pills (`Fact`, `Preference`, `Setup`, `Decision`), inline `Pin` toggle button, rounded `.search-box` filter, polished empty state with one-click starter chips, and cleaner preset/action buttons in **Voice**.
- **Code Mode craft upgrades (0 extra `SYSTEM_PROMPT` tokens)**: expanded diff-scoped post-edit linters/formatters (`ruff format`/`black`, `eslint`, `gofmt`, Windows `tsc.cmd`), added soft advisory code-craft nudges (`code_craft.py`: oversized functions, deep nesting, bare `except:`, stubs/TODOs, duplicate blocks; opt-out via `HARNASS_NO_CRAFT_CHECK=1`), added opt-in **Code craft review** in **Settings → General** (off by default), and one-line repo style-tool detection in Code session start.
- **Cross-theme UI consistency**: replaced undefined `--bg-subtle`/`--color-danger` and hardcoded status hex colors with real `theme.css` tokens, replaced all 5 native `window.confirm()` dialogs with an in-app `<ConfirmDialog>`, styled checkboxes/radios/ranges/selects consistently across Linux/macOS/Windows, and made the artifact preview stage theme-aware.
- **Note for unsigned Windows builds**: without a code-signing certificate, SmartScreen may warn on first run — click **More info** → **Run anyway**.

Earlier highlights:

**v0.5.0 — macOS Apple Silicon (`.dmg`) & `llama.cpp` Metal support.**

- **macOS Apple Silicon installer (`harnassLLM_VERSION_aarch64.dmg`)**: built natively on `macos-15` (`arm64`) alongside the Linux `.deb` and `.AppImage` builds, with GitHub build provenance attestations.
- **`llama.cpp` Metal engine support**: detects Apple Silicon Macs (`Apple M*`), recommends and downloads the official `llama-*-bin-macos-arm64.tar.gz` build with Metal acceleration, and discovers LM Studio macOS backends. Intel Macs report honestly that upstream macOS builds are Apple Silicon only.
- **macOS runtime & UI polish**: `sysctl`/`vm_stat`/`ps` memory and CPU fallbacks, `DYLD_LIBRARY_PATH` cleanup for child processes, `open` instead of `xdg-open` for external links, `Info.plist` microphone permission string (`NSMicrophoneUsageDescription`), `osx-universal2` `sherpa-onnx` voice runtime selection, safe `RLIMIT_AS` handling in document reading, OS-neutral approval/RAM-tooltip text, and `brew` command recognition.
- **Note for unsigned macOS builds**: this `.dmg` is not notarized with an Apple Developer certificate. If Gatekeeper blocks first launch, run `xattr -cr /Applications/harnassLLM.app` once.

Earlier highlights:

**v0.4.10 — Redesigned Chat Spaces UI.**

- **Polished `SpaceDialog` modal**: rebuilt with the native `.dialog-body` and `.dialog-foot` layout, intro header card, one-click starter templates (`Exam Prep`, `Research Notes`, `Work & Docs`), side-by-side Name/Description fields, clean token-counted instructions box, drag-and-drop shared file area available **during creation and editing**, file-type badges (`PDF`, `XLSX`, `DOCX`, `OCR`), and a direct **New chat** footer action.
- **Redesigned sidebar Spaces section**: always-visible `+` button beside `Spaces`, clean `New space` empty-state row, distinct `Layers` icon, doc-count pill, active-space highlight, and quick manage/new-chat row actions.
- **Top-bar Space pill**: chats inside a Space now show a clickable Space pill in the header to jump directly to shared files and instructions.

Earlier highlights:

**v0.4.9 — Memory, Spaces, Live Previews, Excel/Data Sandbox, Git/Worktrees, Dev Servers & Real-Time Voice.**

- **Cross-chat auto-memory**: SQLite + FTS5 persistent memory across chats (secret-scrubbed, KV-stable ≤ 250 tokens), `/remember` and `/forget` slash commands, and **Settings → Memory**.
- **Chat Spaces**: shared folders of PDF/OCR/Word/ODT/Excel/text docs and custom instructions across unlimited chats via existing `doc_fts` retrieval with zero re-uploading.
- **Sandboxed Live Artifacts preview pane**: `Preview` button on `html`/`svg`/`jsx`/`tsx` blocks opens a split pane (`Preview` / `Code` / `Console`) using `<iframe sandbox="allow-scripts">` (never `allow-same-origin`), offline JSX/TSX transpilation via `sucrase` with built-in hooks runtime, default offline CSP + per-artifact external assets toggle, nonce-verified console bridge, responsive viewports, and one-click error fixes.
- **Native Excel (`.xlsx`) reader & Python for tables** (only really locked in since 0.6.5, see above): zero-dependency stdlib `.xlsx` parser with `unit="sheet"` citations plus a resource-capped `analyze` tool (`harnassllm run-sandbox`) with built-in pure-Python SVG chart generation (`harnass_plot`).
- **Built-in Git panel & isolated Git worktrees**: visual **Git** tab in Code mode (status, diffs, stage/unstage/discard, commit, branches, log) plus opt-in isolated Git worktrees (`New session in isolated Git worktree`) with Diff, Merge, and Discard actions.
- **Background dev servers & localhost inspection**: process-group-managed dev servers (max 3, 500-line scrubbed logs, guaranteed cleanup), `Servers` tab opening live localhost previews in the artifact pane, and strictly localhost-only `inspect_page`.
- **Real-time voice-to-voice + simultaneous text (Chat & Code)**: single offline `sherpa-onnx` engine downloaded on demand under `~/.config/local-harness/voice/` (`Fast` Zipformer + Piper default, optional `Studio` Kokoro & `Multilingual` SenseVoice), live clause-pipelined TTS with Markdown/code stripping, pre-cached anti-stall status cues, instant barge-in, **Settings → Voice**, and mic toggle in both Chat and Code modes.
- **Zero-prompt-overhead Chat anti-hallucination & accuracy**: deterministic Python math verification via `calculator.py`, `web_rule` freshness detection with one-click **Check on Web**, post-answer fabricated URL and quote verification against retrieved web/document sources, honest keyword-miss notices in `doc_lookup`, and adaptive low-temperature decoding (`0.2`) on grounded Chat turns (zero tokens added to `CHAT_SYSTEM_PROMPT`).
- **Improved zero-token skill router**: fixed cross-mode Code-skill suppression in Chat mode, added calibrated Chat intent scoring, collocation/resolved guards (`memory blocks`, `works now`, `verify the syntax`), contrastive `trying to add ... but ...` bug routing, explicit deliverable signals (`commit message`, `Dockerfile`, SQL schema edits), and silent wrong-output detection (`wrong-result`). Raised `BY_MODEL` long-message accuracy from `83.7%` (`139/166`) to `92.8%` (`154/166`) and held-out leave-one-out accuracy from `76.1%` to `77.4%` across 3,675 examples while keeping `BY_HAND`, `COVERAGE`, and `EVERYDAY` at `100%`.
- **CSP, microphone permission & CI stability**: tightened Tauri CSP for sandboxed previews/local WebSockets, WebKitGTK microphone permission hook on Linux, and stabilized `e2e/editor.spec.ts` typing thresholds.

Earlier highlights:

**v0.4.8 — Popover Layering, Header Title & Permission Fixes.**

- **Context breakdown popover layering fix**: portaled `ContextPopover` to `document.body` (`z-index: 60`) and added `z-index` layering on `.topbar` and `.composer` so chat bubbles no longer paint over open popovers or menus when visual effects are enabled.
- **Top-bar title truncation fix**: fixed `.topbar h1` / `.topbar-title-btn` layout so short titles (like `"Gemma"`) display in full instead of truncating early.
- **Honest EngineCard memory label**: clarified `(model X.X GB)` as `(proc X.X GB)` with a tooltip explaining `/proc` RSS vs memory-mapped model files and Vulkan/GPU memory.
- **Permission approval fixes**:
  - Sensitive file edits are now enforced `Approve once` only end-to-end (no dead session/always buttons).
  - Clear per-target labels (`Allow this file in session`, `Allow this command in session`, `Allow this tool in session`) and tooltips on `Always allow`.
  - Session grants now persist per session in SQLite across app restarts.

Earlier highlights:

**v0.4.7 — Headless Benchmark Mode & Harbor Adapter.**

- **Non-interactive one-shot CLI (`harnassllm run`)**: runs coding tasks headlessly inside Docker containers with `--full-access`, `--prompt` / `--prompt-file`, `--trajectory-out`, `--quiet`, and clean exit codes (`0` completed, `1` error, `2` aborted).
- **OpenAI-compatible env vars**: `OPENAI_BASE_URL`, `OPENAI_API_KEY`, and `OPENAI_MODEL` now configure headless CLI runs automatically (CLI flags > env vars > `settings.json`).
- **Opt-in `--benchmark-mode` / `HARNASS_BENCHMARK_MODE=1`** (normal desktop defaults untouched): raises max steps (`60` → `150`), raises compaction threshold (`10,000` → `40,000` tokens), and converts repeated large-overwrite refusals into a one-time soft warning per file so intentional rewrites succeed on retry.
- **Harbor (`harborframework`) adapter**: added `benchmarks/harbor_agent.py`, `benchmarks/install_harnass.sh.j2`, and `benchmarks/README.md` with ATIF JSONL trajectory export for Terminal-Bench 2.1 and DeepSWE v1.1.

Earlier highlights:

**v0.4.6 — Visual Effects Toggle, Auto-Title & UI Polish.**

- **One-click Visual effects toggle** (sidebar footer, **Settings → General**, and `Ctrl+K`) enabling or completely disabling frosted blur/glassmorphism, gentle animations, and lightweight **Welcome dashboard cards** (blur is always suppressed in High-Contrast AAA mode, and animations stop under reduced motion).
- **Smarter auto-title & click-to-rename header**: strips greeting/polite lead-ins cleanly without extra model tokens, and clicking the chat title renames it inline.
- **Collapsible & copyable inline command output**: status badge, line count, one-click `Copy`, and auto-collapse for long outputs (>12 lines / 1,000 chars).
- **Clickable context breakdown popover**: clicking `X% of context` shows a stacked bar across system prompt, tools, project notes, skills, attached files, chat history, and free headroom.
- **Reading width toggle (`Standard` / `Wide`)** in **Settings → General** and `Ctrl+K`.
- **Full-window file drag-and-drop overlay** across the entire chat pane.

Earlier highlights:

**v0.4.5 — Chat Commands, Offline PDF OCR, Branching, UX Polish & Provenance.**

- **Opt-in Chat commands (`Commands` toggle)** next to `Web`, plus one-click inline **Run** buttons on suggested shell commands in Chat. Safe read-only system checks run right away; mutating and package-install commands ask first and use your system's native `pkexec` password prompt (`Approve once` only).
- **Offline scanned PDF OCR** using local `tesseract` (no cloud or vision fallback for PDFs).
- **Chat branching**: fork any non-archived message into a new chat with a clickable link back to the parent conversation.
- **Chat & engine polish**: dismissible routed skill pill, smart `Show it` hiding, collapsible long user pastes, floating Jump to bottom / New output button, live streaming `tok/s` and KV Warm/Cold indicator, engine backend badge and RAM usage bar.
- **Keyboard & visual polish**: arrow-key navigation in Composer `/` & `@` menus and tablists, Unified/Split diff toggle, Small/Default/Large text sizes, High-Contrast WCAG AAA themes, faster startup (no 60-request polling waterfall), shared editor syntax worker, and cross-paragraph Markdown reference links/footnotes.
- **Build provenance attestations** (GitHub Sigstore) for official release packages built from `main`.

Earlier highlights:

**Research.** A new tab beside Chat. Ask a question that needs more than one look, and the app splits it into parts, decides for each whether the model knows it or the web is needed, reads the pages and writes a report. Every fact from the web has a quote that the app checks, and a click on its number shows where it is from. What only the model says is marked. It can also:

- **solve a problem** in two ways, where the app does the arithmetic
- **compare papers** in one table. It searches OpenAlex, arXiv and Europe PMC and reads free papers whole. Not every paper it finds fits, so look through the list
- **find new ideas** and look for each one whether it exists already. Small models mostly have ordinary ideas
- use **your own PDF and Word files** as sources
- copy the sources or save them as BibTeX

![A finished research with its short answer and its sources](https://github.com/Arpit104147/harnassLLM/raw/main/docs/pictures/research.png)

**Pictures that move.** Ask "Show me how bubble sort works", or press **Show it** under an answer. The app draws trees, sorting, graphs, flow charts, timelines, functions and charts, and you go through them step by step. Math formulas are shown as formulas.

![An answer with a search tree that can be gone through step by step](https://github.com/Arpit104147/harnassLLM/raw/main/docs/pictures/show-it.png)

**Code mode looks at its own work.**

- After every change, the app reads the file again and names a new mistake with its line, so that the model repairs it at once.
- In a long job, the third try starts over with clean files. If nothing works, the best try stays.
- After a finished task, the model looks at its changes once more. A mistake only counts if a small test proves it.
- A new switch under **Settings**, **General** runs your project's tests after each answer that changed files.

**Settings** are simpler: one setting in each row, and **Model source** asks only for what your choice needs.

If you have version 0.4.3, press **Update now** in the sidebar.

New in 0.4.3: set everything up with one click on a new computer, update with one click, **Report a problem** under **Settings**, **Help**, other names for chats, chats pinned to the top, and links that open in your browser.

New in 0.4.2: drop a PDF, Word or LibreOffice file into a chat and ask about it. Of a long one, the app looks up the pages that fit your question and says where they are from. It cannot read scanned pages. Also three skills: Linux help, Study plan and Short notes.

New in 0.4.1: after a model was unloaded, it does not have to read your whole chat again. It keeps what it has read on the disk (switch and limit under **Settings**, **Long chats**).

New in 0.4.0: an editor of its own next to Chat, Code and Models, to write code by hand without a model, and a quiet line in the sidebar when a new version is out (switch it off under **Settings**, **General**).

![The editor](https://github.com/Arpit104147/harnassLLM/raw/main/docs/pictures/editor.png)

New in 0.3.3: Chat adds a skill only when your message clearly asks for it and answers more briefly, and two sliders under **Settings**, **Long chats** set when older messages are put away.

CUDA and ROCm have not been tried on real cards yet. [Tell us](https://github.com/Arpit104147/harnassLLM/issues/new/choose) how it goes.

![A long job with its list of tasks](https://github.com/Arpit104147/harnassLLM/raw/main/docs/pictures/long-job.png)

## Which file do I need?

| File | For |
|---|---|
| `harnassLLM_VERSION_amd64.deb` | Ubuntu 22.04 or newer. The app appears in your app menu |
| `harnassLLM_VERSION_amd64.AppImage` | Other Linux systems. Nothing gets installed |
| `harnassLLM_VERSION_aarch64.dmg` | macOS on Apple Silicon (M1 or newer). Uses Metal |
| `harnassLLM_VERSION_x64-setup.exe` | Windows 10/11 (64-bit). CUDA, Vulkan, ROCm, or CPU |
| `harnassllm-cli-VERSION-linux-x86_64.tar.gz` | The command line without the window, for servers and containers |
| `SHA256SUMS.txt` | To check that a file arrived undamaged |

You need a 64-bit Linux PC, Apple Silicon Mac, or 64-bit Windows PC, and enough memory for your model: roughly the size of its file, plus some room for the chat. A separate graphics card is not needed.

## Install on Windows (x64)

1. Download `harnassLLM_VERSION_x64-setup.exe` below and run it.
2. If SmartScreen shows "Windows protected your PC" (unsigned build), click **More info** → **Run anyway**.
3. Open **harnassLLM**. In **Models → Engine**, download the **Recommended** build (CUDA, Vulkan, or processor only).

## Install on macOS (Apple Silicon)

1. Download `harnassLLM_VERSION_aarch64.dmg` below.
2. Open it and drag **harnassLLM** into **Applications**.
3. If macOS says the app cannot be verified (unsigned build), run:
   ```
   xattr -cr /Applications/harnassLLM.app
   ```
4. Open **harnassLLM**. In **Models → Engine**, **Metal** is recommended automatically.

## Install on Ubuntu 22.04 or newer

1. Download `harnassLLM_VERSION_amd64.deb` below.
2. Open a terminal in the folder with the file and run:
   ```
   sudo apt install ./harnassLLM_VERSION_amd64.deb
   ```
3. Open **harnassLLM** from your app menu.

To remove it again, run `sudo apt remove harnass-llm`. Your chats and settings stay.

## On other Linux systems

1. Download `harnassLLM_VERSION_amd64.AppImage` below.
2. Right-click the file, open its properties and allow it to run as a program.
3. Double-click it.

To check a file, run `sha256sum --check --ignore-missing SHA256SUMS.txt` in the folder with both files.

## The first start

Press **Set everything up**, and write when it is done. It downloads about 3 GB. Or choose for yourself:

1. Open **Models**, then **Engine**, and press **Download** in the row marked **Recommended** (about 30 MB, CUDA and ROCm are much larger).
2. Open **Find models** and download a model, or add the folder where you already have some.
3. Choose the model in the message box and write. It loads with your first message.

## What the app can do

- **Chat** without a project, with text files, pictures and web search.
- **Code** in a project folder. The model reads, searches and changes files and runs commands. You choose what it may do without asking, and each changed file has an Undo button.
- **Long jobs**: the app splits a big piece of work into small tasks, tests each one and waits for you if one does not work.
- **Models**: use the ones on your computer, download more from Hugging Face, and set how each one loads. Or connect LM Studio, Unsloth Studio or another server.
- **Less to read for the model**: older messages are put away and come back when a new message needs them, and a map of the code saves reading whole files.
- **Skills** for typical work such as fixing an error, **extra tools** (MCP), and a **profile**, so that the model knows how you like your answers.

The [README](https://github.com/Arpit104147/harnassLLM#readme) shows all of it, with pictures and measured speeds.

## Good to know

- Small models make mistakes. Read what you approve.
- With the built-in engine, your chats stay on your computer. Web search, downloads and extra tools use the internet when you use them.
- Extra tools that need a sign-in on a website do not work yet.
- The app tells you about new versions, but only installs one when you press **Update now**.
- Something does not work? [Tell us](https://github.com/Arpit104147/harnassLLM/issues/new/choose) what you did and what happened. **Settings**, **Help** has the text that goes with it.

This project was made with the help of three AI models, Claude Opus 5.6, Gemini 4 Hydrogen and Gemini 4 Neon.
