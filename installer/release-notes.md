Chat and code with language models that run on your own Linux computer. Everything the app needs is inside, so you do not have to install Python.

## New in this version

**Chat answers what you asked.**

- **The right skill, or none:** Chat sometimes sent the rules of a wrong skill along with a message. The small Qwen3-VL-4B then answered "make a timetable for my exams" with a quiz question. Now a skill is added only when your message clearly asks for what it does, such as "summarize this" or "quiz me". Of 75 everyday messages that were new to the app, 69 were handled right, before it was 56.
- **Shorter answers:** in Chat, the model is told to do exactly what the latest message asks, briefly and in its language. For the same seven questions, Qwen3-VL-4B needed 93 seconds instead of 153.
- **Long chats:** two sliders under **Settings**, **Long chats** set when older messages are put away and how much stays. A chat is now always shortened before the context of your model is full. Until now, a model with a small context could reach its limit first.
- Your own skills and skills you choose yourself work as before.

New in 0.3.2: the load window with all settings in one place, a gear for each model, the same window in Chat and Code, the settings for models with experts, and **Memory-map (mmap)** for models bigger than your memory.

![The load window](https://github.com/Arpit104147/harnassLLM/raw/main/docs/pictures/load-window.png)

CUDA and ROCm have not been tried on real cards yet. [Tell us](https://github.com/Arpit104147/harnassLLM/issues/new/choose) how it goes.

![A long job with its list of tasks](https://github.com/Arpit104147/harnassLLM/raw/main/docs/pictures/long-job.png)

## Which file do I need?

| File | For |
|---|---|
| `harnassLLM_VERSION_amd64.deb` | Ubuntu 22.04 or newer. The app appears in your app menu |
| `harnassLLM_VERSION_amd64.AppImage` | Other Linux systems. Nothing gets installed |
| `SHA256SUMS.txt` | To check that a file arrived undamaged |

You need a 64-bit computer with an Intel or AMD processor, and enough memory for your model: roughly the size of its file, plus some room for the chat. A graphics card is not needed.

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
- The app does not update itself. To update, install the newer file in the same way.
- Something does not work? [Tell us](https://github.com/Arpit104147/harnassLLM/issues/new/choose) what you did and what happened.

This project was made with the help of two AI models, Claude Opus 5.6 and Gemini 4 Hydrogen.
