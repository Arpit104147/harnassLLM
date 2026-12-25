# Accessibility

Everyone should be able to use harnassLLM. The goal is level AA of the [Web Content Accessibility Guidelines 2.2](https://www.w3.org/TR/WCAG22/). It has not been checked by an independent expert.

## What works today

- **Contrast:** all text colours have a contrast of at least 4.5 to 1 in the light and the dark theme, and at least 7 to 1 in the high-contrast light and dark themes (WCAG AAA). Automatic tests check all four.
- **Text size & reading width:** Small, Default and Large reading sizes, plus Standard and Wide reading widths, can be chosen under **Settings**, **General**.
- **Visual effects toggle:** One click in the sidebar footer, **Settings → General**, or the command palette disables blur/glassmorphism, animations, and Welcome dashboard cards. High-contrast mode automatically turns off blur and translucency to preserve AAA contrast.
- **Keyboard:** menus, dialogs, tabs and buttons can be reached and used without a mouse. `Ctrl+K` opens a list of everything the app can do, and `Esc` closes windows or stops an answer.
- **Focus** is visible. Dialogs keep it inside and give it back when they close.
- **Names:** buttons that only show a picture have a name for screen readers. Progress and confirmations are marked as status messages.
- **Movement:** animations are switched off when your system asks for less motion.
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
