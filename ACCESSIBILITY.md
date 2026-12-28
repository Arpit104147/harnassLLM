# Accessibility

Everyone should be able to use harnassLLM. The goal is level AA of the [Web Content Accessibility Guidelines 2.2](https://www.w3.org/TR/WCAG22/). It has not been checked by an independent expert.

## What works today

- **Contrast:** in all eight designs, light and dark, all text colours have a contrast of at least 4.5 to 1, also on the see-through panels of the design Glass. The high-contrast colours, which replace those of the design, have at least 7 to 1 (WCAG AAA). Automatic tests check all of them.
- **Text size and reading width:** Small, Default and Large text, and a Standard and a Wide column, can be chosen under **Settings**, **Design**.
- **Less movement:** the switch **Animations** under **Settings**, **Design** turns all small movements off, and so does the setting of your system for less motion.
- **Keyboard:** menus, dialogs, tabs and buttons can be reached and used without a mouse. `Ctrl+K` opens a list of everything the app can do, `Ctrl+1` to `Ctrl+5` go to the five screens (in the app's own window), `Ctrl+B` hides the list at the side, and `Esc` closes windows or stops an answer.
- **Focus** is visible. Dialogs keep it inside and give it back when they close.
- **Names:** buttons that only show a picture have a name for screen readers. Progress and confirmations are marked as status messages.
- **Small windows and zoom:** the interface adapts down to the width of a phone.

## Where it is used and tested

The app runs on Linux, as a desktop window or in a browser. The automatic tests use Chromium. Other browsers and assistive technology have not been tested yet.

## Known gaps

- Nobody who uses a screen reader every day has tested the app yet.
- The terminal panel is hard to read with a screen reader. The same output also appears in the chat when the model runs a command.
- The project map is a picture. The list below it holds the same information as text.
- The interface is only in English.

## Tell us about a barrier

Open a [bug report](https://github.com/Arpit104147/harnassLLM/issues/new?template=bug_report.yml) and say what you wanted to do, what got in your way, and which browser, screen reader or other tool you use. Barriers are treated as bugs, not as wishes.
