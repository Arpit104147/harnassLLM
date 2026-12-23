Chat and code with language models that run on your own Linux computer. Everything the app needs is inside, so you do not have to install Python.

## New in this version

A new way to load a model:

- **List and side panel:** each model in the list has a gear and a "…" menu. The gear opens a side panel with the settings remembered for the model. They are saved as you change them.
- **Load window:** **Load model** opens a window with all settings, with sliders, switches and menus. The memory the model will need stays in view. **Show advanced settings** shows or hides the rest.
- **Remember settings:** ticked, they are kept for the model. Not ticked, they hold for this load only.
- **From Chat and Code:** the gear in the model menu opens the load window, so you do not have to leave your chat.
- **Models bigger than your memory:** with **Memory-map (mmap)** they can be loaded and are read from the disk, which is slow. Saved that way, they load by themselves with your next message.
- **Models with experts** (mixture of experts) get their three settings. Other models do not show them.
- **New in 0.3.1:** the Engine page recommends and updates an official llama.cpp build for your graphics chip, and poems and stories no longer get the instructions for letters.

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
