"""Messages with words such as "don't change", to measure whether the app reads them right.

WISHES want an answer, and no changed file. In ORDERS, something has to be made or changed, and the words only say what
the new thing does, or what has to stay as it is. REPORTS are about something that does not change, although it should.

How many of them were read right:

                   0.8.10       now
WISHES             99 of 127    all
ORDERS             24 of 130    all
REPORTS            33 of 57     all
WISHES_BY_MODEL    52 of 79     all
ORDERS_BY_MODEL    78 of 111    all

"All" says little, because most of them helped to write the rule. The last 61 by the model did not. At first sight, 30
of 32 wishes and 29 of 29 orders were right (0.8.10: 20 and 21), and no wish got a skill that edits files.
"""

from __future__ import annotations


def _messages(text: str) -> list[str]:
    """One message per line, in which "\\n" stands for a line break."""
    return [line.replace("\\n", "\n") for line in text.strip().splitlines()]


WISHES = _messages("""
just look at the login code, don't change anything
explain how the cache works. do not modify any files
why is the header blue? dont touch anything
what does this function do? no changes please
check the api for bugs without changing the code
review my last commit, change nothing
tell me how you would fix it but don't edit anything yet
fix it, but do not change anything yet
read through the project and tell me what is bad, no edits
make a plan for the dark mode, don't change any files yet
look at cart.py without editing it
only describe what you would do
find the bug in the parser but dont fix it, change nothing
don't change anything, just tell me where the port is set
analyse the performance and write me a report, don't touch the code
is the config ok? never edit it without asking
can you look why the tests are slow, do not touch any file
show me where the user is saved, no changes
go through the css and list what is unused. don't edit anything
i only want to understand the code, dont modify it
what would break if i rename total()? don't do it, dont change anything
compare both versions and tell me which one is better, without changing them
how would you split this file? just describe it
please explain the error first and don't touch the code
look over the readme, no edits please
add nothing and change nothing, only check if it compiles
debug this with me, but don't modify the files
where is the timeout set? don't change it
plan the migration to postgres. Do not edit any code for now.
walk me through the auth flow step by step, no code changes
hey can you see whats in config.yaml, dont modify it
why r the tests failing?? plz dont change anything i just wanna know
take a look at the db schema and tell me if its normalised. no changes.
i want a second opinion on this function, leave the file as it is
which files would you touch for a dark mode? don't start yet
audit the auth code for security holes without touching the repo
summarize what this script does, do not edit
help me understand useEffect in App.tsx, don't change the file
before we start: list all places where the price is rounded, no edits
only tell me how to fix the crash, i will do it myself
estimate how long a migration to typescript takes, don't touch any code
check if there are memory leaks. don't change any file, just list them
what is the purpose of utils.py? please don't edit anything
dont change a thing, i only need to know where the api key is read
read the logs and find the reason for the timeout, without changes
give me a list of all routes without touching the code
give me an overview of the project without changing anything
i want a report about the performance without touching the code
i need a plan for the login page without changing the files
create a security audit of the login without changing the code
make suggestions for the header without changing it
update me on the state of the tests, without changing anything
make sense of this file for me without changing it
review and improve the parser, but don't touch the code yet
refactor cart.py, but do not edit the file yet, first show me the plan
make the header blue. do not change the code before i say so
implement the payment flow, but don't write any code yet
add a dark mode, but don't start yet, first tell me the steps
write down what is wrong with the api, don't change the code
make a review of the last commit without editing the files
create a diagram of the modules without changing the project
get me a list of unused functions, no edits
make a table of all settings and their defaults, dont touch the files
draft a reply to the bug report without touching the repo
write a short explanation of the cache for a new colleague, no code changes
make notes about the database schema without changing it
prepare a summary of the changes since monday without editing anything
i want to know how to fix the crash without you changing the code
add your thoughts on the design, no changes to the files
translate this error message for me, dont change any files
Fix the login\\nDo not change anything yet
explain the login but do not\\nchange anything
look at cart.py - don't touch the code
find the bug in the parser but don't fix it
tell me what is wrong with the header, dont fix anything
dont chnage anyting, just tell me what the function does
why is it so slow?? pls dont toch the code
analyze the code and create a report without changing it
go through the api and write a list of problems, no code changes
let's talk about the design of the cache first. don't write code yet
convert 5 miles to km, don't change any files
extract all todos from the project and list them, no changes
the build is red. don't change anything until i say so, just look at the log
i want to understand the reducer. don't edit it
Review the parser.\\n\\n- list the bugs\\n- do not edit any files
fix the bug? no, first explain it and don't change anything yet
make a plan for the refactoring and don't touch the code before we agreed on it
i need a list of all api calls, don't edit anything
important: don't change anything. where do we save the token?
what would you improve here? leave the code alone for now
compare main.py with old_main.py without editing either of them, no changes please
before you touch anything: explain how the cart works. do not change any files
just check the types, don't fix them yet
create a diagram of the login flow, dont modify any files
write a summary of what changed since friday, no edits please
rewrite this function here in the chat, don't edit the file
fix the bug in the parser but don't touch the code, just the idea
how would you fix the crash in cart.py? don't touch the file
refactor the cart class, but don't change my files, i will copy it myself
improve this query but don't edit the file
fix the crash, dont touch the code
simplify this function and don't edit anything, i paste it myself
suggest changes to cart.py without changing it
propose a better folder structure, but don't move or change anything
check the parser. if you find a bug, don't change anything
if you find a problem don't change any files, tell me first
i don't want you to touch anything, i only have a question about the cache
you must not change anything, just look around
please avoid changing any files while you look for the reason
make no changes, i want to know why the test fails
the code should stay untouched. where do we check the password?
don't make any changes, what does the reducer do
explain this file dont change it
nothing should be changed, only tell me if the config is valid
keep the files unchanged and tell me what the script does
fix the crash in cart.py, just the idea please
refactor cart.py, but don't write any code, only the plan
fix the bug, no code changes, i only want to know the reason
add a dark mode, just a plan for now
implement the import but don't start before we agreed on the plan
i only need an explanation of the reducer, no edits
i just want your opinion on the folder structure
do not edit existing files, just tell me what is missing
show me what you would do, but don't touch any code
check the css, no code changes
what does this do? don't change a single line of code
list the unused files, don't delete anything
""")

ORDERS = _messages("""
write a function sorted_copy(items) that returns a sorted copy without modifying the original list
add a --dry-run option to clean.py that shows what would be deleted without changing anything
build a small todo program. for an unknown id print Error and exit with code 1 and change nothing
implement a stack in java with a peek method that returns the top without changing the stack
make an undo button that restores the text without touching the cursor
add dark mode but don't touch the header
fix the login bug without changing the tests
write tests for the parser without changing the code
make the sidebar wider, don't change the colors
refactor the cart class, but dont edit the public methods
add a preview that shows the new layout without editing the page
write a merge function that takes two lists and never changes them
update the readme but dont touch the code
create a config loader. if the file is broken, never change it
translate the app to hindi, don't change the variable names
i need a function that finds the largest number without changing the array
rename total to sum_all without touching the docs
make the page faster without changes to the design
write a python function that removes duplicates from a list without changing the order
reverse a string in place without modifying the spaces
add a filter to the table that hides finished tasks without changing the data
solve this: rotate the matrix by 90 degrees, do not modify the input matrix
create a script that checks all links in the docs and reports broken ones, it must not change any file
build a calculator, if the input is invalid show an error and don't change the result
write a validator that returns true or false and never modifies its argument
add a confirm dialog. when the user presses cancel, change nothing
make the button bigger but don't change anything else
port the script to python 3 with no changes to the output
write sql that lists the users without editing the table
add a version command. it prints the version without touching the database
center the logo, don't touch the rest of the page
remove the old api routes but don't edit the new ones
add a button to copy a line without changing the clipboard history
generate a chart from sales.csv, dont modify the csv
use a cache for the user list but don't change the interface of the function
give me a python script that counts the words in a file without changing it
fix the null error in checkout but dont touch payment.py
write a cpp function to find the second largest element, do not modify the array
add pagination to the users table without changing the api
make a snake game in one file. when the game is over, don't change the score
clean up utils.js, no changes to the public functions please
implement undo in the editor, it should never touch files on the disk
change the font of the title but don't edit the css of other pages
write a bash script that prints the biggest files and never changes or deletes anything
refactor without touching the tests
create an api endpoint that returns the settings without changing them
speed up the search without changing the results order
add a column to the report, don't modify the existing columns
build a viewer for csv files that does not edit them
set the timeout to 30 seconds and do not change any other setting
convert the images to webp without touching the originals
remove the console.logs, don't change anything else pls
write a decorator that logs calls without changing the function
update the version number in all files but dont edit the changelog
make a copy button for the code blocks. dont touch the markdown parser
sort the list by date without modifying the data in the database
write a migration that adds a column without touching the old rows
make a list component that scrolls without changing the page
create a report page in the admin area without changing the menu
write a plan command for the cli that shows the steps without changing the files
add a summary line to the table, don't change the header
give me a function that rounds prices without changing the input
create a table of contents in the readme, don't touch the other sections
make a review page where users rate a product, don't touch the shop page
Add a config loader.\\nIf the file is broken,\\nnever change it
write a function that sorts the list without\\nchanging the original
add a --check flag: only print the differences, don't change anything
Given an array of integers nums, return the duplicate number. You must solve the problem without modifying the array nums.
find the second largest element in an array without modifying it
check if a string is a palindrome without changing it
add a mode where users can only look at the page
make a todo list in html without changing the css files
make a table component, only show the names
write a review form without touching the shop page
add descriptions to all functions without changing the code
write a summary into docs/summary.md without touching the code
the sidebar is fine, don't touch it. make the header smaller
make sure only the owner can delete it, don't change the other rules
build a viewer for csv files. never edit them
make a read-only page. it lists the users and changes nothing in the database
give me code that sorts a list without changing it
create a backup script. for every file copy it, don't change anything in the source folder
i want a button that copies the text without changing the selection
Write a program that removes duplicate lines.\\nKeep the order. Do not change the input file.
make a notes app without touching the old notes
add a report button, dont touch the rest
write a parser. wrong input: change nothing and return false
make a list component that scrolls, don't change the page around it
fix the crash in cart.py, only show me the diff when you are done
Build a linter. It reads all files and prints the problems. Do not change any files.
You are given a broken repo. Find the bug and fix it. Do not modify the tests.
Create a script that renames photos by date. Do not change any files in other folders.
add a new endpoint, don't touch the existing files
set up the project and install the packages, don't change the code
make a backup of the folder, don't change the files
fix the readme, don't touch the code
fix the tests, don't change the code
translate the strings to hindi, don't touch the code
clean up the css, don't touch the code
fix the typo in the docs but do not change the code
write a program that reads config.ini and prints the values. do not change the file.
update the version number, don't touch the code
refactor cart.py but don't change the code in utils
rename the images, don't touch the code
improve the error messages, don't edit the files in vendor
add a test for the login, don't touch the code
optimize the images without changing the files on disk
fix the header, don't change any other files
fix the header, don't touch any other file
add a login page, don't change existing code
add a login page, don't change any existing code
update the readme, no code changes
add a test for the parser, no code changes please
update the packages but don't edit any code
write the docs, don't change any code
fix the header but do not make any unrelated changes
fix the header and change nothing else
fix the header, no changes elsewhere
make a timer, don't start before you press the button
don't write any code before you understand the project. then add a dark mode
the page shows only reviews, but it should show the products too. fix it
the form is not asking for the password anymore, repair it
users can only compare two items, make it three
the notes page shows just notes, the title is missing
fix the total, don't change more than needed
add a dark mode, don't break anything
Refactor the parser. You should not modify any files that are not related.
do not create new files, put the function into utils.py
don't change the code style, only fix the bug
add notes to the app, just notes for now, no pictures
""")

REPORTS = _messages("""
the price never changes when i pick another size
the numbers don't change when i add an item
why do the totals not change after a refresh?
my edits don't touch the file at all, what is wrong
git says no changes but i edited the file
the save button changes nothing in the database
if i don't change anything the app still says unsaved
when i edit a file and don't change anything, it still saves a new version
i did not change anything but the tests fail now
i don't make any changes, but git shows some
why does git show no changes?
why are there no changes in the diff view
i reloaded the page, still no changes.
why do the values never change?
the header does not change its color in dark mode, fix it
the counter never changes. repair it please
my changes don't fix it, the crash is still there
no changes added to commit, what does that mean and how do i commit
without changing anything the build broke over night
the settings page shows no changes after saving, please fix
the labels don't change when i switch the language
all totals don't change after the update
i deleted a row but the numbers don't change
the filters are set but they don't change the list
my settings don't change anything in the app, whats wrong
why do the buttons never change their color
no changes were saved although i pressed save
no changes detected by the watcher, how do i fix that
the css files don't change after the build
since yesterday the graphs don't change any more
screen stuck on old version
data not updating after refresh
button click doesn't trigger action
input field stays empty even after typing
graph doesn't recalculate after filter
status bar shows outdated info
search results not changing with query
form submit fails but no error shown
tab switch doesn't update view
notification disappears too soon
dropdown list stays static
table rows don’t refresh on sort
the two pages have the same title and never change
The UI component doesn’t update when the state changes, even after triggering the setState method.
The dropdown menu retains its old value even after selecting a new option, despite the handleChange function being called.
The API response doesn’t trigger a re-render; the component stays frozen after receiving data from the fetch request.
The chart doesn’t refresh its data when new values are pushed to the state array, even though the state is being updated.
The form field loses focus and doesn’t re-render when the user submits the form, despite the submit handler being called.
The spinner doesn’t disappear after the async operation completes, even though the loading state is set to false.
The navigation bar doesn’t update its active route when the user clicks a link, despite the route changing in the router state.
The modal doesn’t close when the user clicks outside of it, even though the onClose handler is triggered.
The list doesn’t update its items when the data is passed from the parent component, despite the props changing.
The button doesn’t change its text after clicking, even though the state is being updated and the text setter is called.
The pagination controls don’t change the page number when clicked, even though the page index is being updated in the state.
The input field doesn’t reflect changes when the user types, despite the onChange event handler being called.
The error message doesn’t re-render when the validation fails, even though the error state is being set.
The dropdown doesn’t update its selected value when a different option is clicked, despite the onClick handler being triggered.
""")

# Written by Qwen3-VL-4B
WISHES_BY_MODEL = _messages("""
i need the exact steps to debug this memory leak in my rust app without touching a single line of code
can you break down the architecture of this microservice in 3 bullet points no code changes
i need a list of free tools that can analyze my code for bugs without touching my project files
i need a review of my current project structure and what improvements can be made without changing files
can you give me a plan for improving my code's performance without touching any existing code
how do i know if my server is under memory pressure without altering any config files
i need an explanation of how to implement a caching layer without modifying my existing code
can you give me a list of best practices for writing unit tests without touching the code
explain the difference between a local dev environment and a production environment without altering any files
what are the top 3 ways to improve code readability without touching any existing lines
i need a review of my current codebase and what changes are needed without modifying any files
what are the 5 most common security issues in web apps and how to fix them without altering code
can you give me a plan for migrating to a new framework without touching any existing files
what is the best way to handle API rate limits without changing any existing code
i need an opinion on whether my current architecture is scalable without altering any files
how do i know if my server is slow and what's the best way to fix it without touching code
can you give me a list of tools that can analyze my code for bugs without touching any files
Hey, can you explain why my function is throwing a TypeError? I don’t want you to alter the code, I’m just trying to understand what’s going wrong.
Don’t touch anything—I’m on a deadline and need this working exactly as is. Please just give me the root cause.
I’m curious—how does this algorithm compare to the one in the paper? No edits, no suggestions—just a side-by-side breakdown.
What’s the best way to optimize this loop without breaking existing logic? I’m not asking for a rewrite, just a tweak suggestion.
I’ve got a bug in the user interface—can you tell me which line is causing it? No changes, no fixes, just diagnosis.
I’m testing if this middleware works with multiple servers—can you validate it without modifying anything I’ve written?
Don’t change a single line, even if it looks like a typo. I’ll fix it myself—just tell me what’s wrong.
How do I debug this async error without touching my promise chain? I’m not asking for a refactor—just clarity.
I need to know how this model handles edge cases. No retraining, no reconfiguring—just explain its current behavior.
I’m wondering if this architecture is scalable. No suggestions to refactor—just a technical analysis of its current state.
Can you compare this API endpoint to the one in our legacy system? I’m not asking for improvements—just a side-by-side check.
No edits, no refactors, no rewrites—just tell me if this module is compatible with v3.5.
I want to know how this UI component renders in different browsers. I’m not asking for a fix—just the output comparison.
Don’t touch my database schema. I’m not asking for optimizations—just confirm if it’s still valid.
What’s the impact of this variable’s scope? I’m not asking for renaming—just tell me the consequence.
I’m curious if this caching strategy is efficient—no code changes, just a performance analysis.
Don’t touch the deployment script. I’m not asking for automation—just tell me if it runs cleanly.
I want to understand how this plugin interacts with the main app. No edits, no patches—just explain the flow.
Please don’t restructure my data pipeline. I’m not asking for improvements—just a description of current inputs/outputs.
How does this error handler behave in production? I’m not asking for debugging—just tell me what logs it generates.
Don’t change the permissions on this folder. I’m not asking for security fixes—just explain what access it grants.
I’m trying to figure out why this test case fails. No rewrites, no modifications—just point me to the line.
I want to compare this algorithm’s output with the benchmark. No code changes—just the comparison table.
Please don’t update my git branch. I’m not asking for merging—just explain what commit I’m on.
I’m wondering how this API endpoint responds under load. No rewrites—just show me the response time graph.
Don’t modify my CI config—just tell me which step is failing. I’m not asking for fixes, just diagnostics.
I need to verify if this dependency is compatible with Python 3.11. No changes to my requirements—just confirm compatibility.
I’m curious if this middleware is blocking or allowing requests. I’m not asking for rewrites—just show me the logic flow.
Don’t touch my error logs—just analyze the pattern. I’m not asking for cleanup—just extract the meaning.
I want to understand how this module integrates with the rest of the app. No refactoring—just a dependency map.
keep it untouched, no edits, no files touched, just spit out the truth
don’t touch a thing, I’m not asking for a refactor, just the answer
what’s the output of that function, leave the code alone like a monk in a temple
i’m watching this from a distance, don’t change a single line, just explain
no files, no edits, no commits — just the answer in plain text
leave the file in its current state, i’m not a developer, i’m a curious bystander
what’s the error, but don’t touch the code or the logs, just tell me
don’t rewrite, don’t replace, don’t even look at the syntax — just reply
this is a test, not a mission, so don’t touch anything, just answer
no modifications, no deletions, no additions — just the core insight
don’t even blink, i’m not asking for a patch, i’m asking for a hint
keep it as is, i’m not touching anything, just giving you a question
what does this line do, but don’t touch the file or the history
no code, no files, no changes — just the answer, raw and unedited
i’m here to learn, not to restructure, so leave everything as is
don’t touch, don’t tweak, don’t even think about editing — just answer
what’s the purpose of this API call, keep the code untouched
no files, no edits, no save — just a reply, no extra stuff
don’t change anything, i’m just here to know what this does
keep it exactly as is, no changes, no comments, just the answer
no files, no edits, no commits — just the answer in your own words
don’t touch a line, i’m not asking for a refactor, just a reply
what does this function return, but leave the code untouched
no changes, no edits, no files touched — just the answer, plain and simple
i’m not asking for a rewrite, i’m asking for a truth, keep it as is
don’t even glance at the code, just tell me what it does, no changes
no files, no edits, no commits — just the answer, no extra files
keep it untouched, i’m not a coder, i’m just here to learn
don’t touch, don’t edit, don’t save — just answer me, please
what does this script do, but leave the code in its current state
no changes, no edits, no files — just the answer, no more, no less
don’t touch, don’t edit, don’t even look — just reply, plain and simple
""")

ORDERS_BY_MODEL = _messages("""
add a button to the top right corner without changing the footer layout
write a function that calculates fibonacci without modifying the existing loop
add error handling to the login screen but leave the ui untouched
change the background color to dark blue without altering the text
add a new tab to the sidebar without breaking the existing nav
write a script that auto-saves every 30 seconds but leave the old save button
add a modal dialog that opens on click without changing the button behavior
create a new menu item without touching the existing menu structure
write a function that returns the current time without modifying system time
add a new feature flag without changing the deployment script
add a tooltip above the search bar without touching the search input
write a function that validates email format without changing the input field
add a new tab to the dashboard without altering the sidebar
write a function that fetches data without modifying the network config
add a new status indicator without changing the existing icon
write a function that reverses strings without touching the input method
add a new permission level without altering the user model
Fix the login function so it ignores case, but keep the password field’s placeholder text exactly as “Enter password”
Make the API call return JSON, but don’t alter the error message format—keep “Error: 404 Not Found” intact
Add a dark mode toggle, but leave the font size at 16px across all screens
Replace the deprecated function with a new one, but keep the old function’s docstring exactly as it is
Change the database connection string to use SSL, but leave the port number at 5432 unchanged
Rewrite the UI to use React, but preserve the original CSS grid layout
Add error handling for network failures, but never modify the “Connection timed out” message
Convert the script to use async/await, but keep the console.log statements exactly as they are
Add a loading spinner during API requests, but don’t touch the header text “Loading…”
Replace the old authentication method with OAuth 2.0, but leave the logout button’s ID untouched
Change the background color to #333, but keep the footer’s copyright text unchanged
Add a confirmation dialog for form submissions, but never change the submit button’s text
Make the code support TypeScript, but keep the original JavaScript console output exactly as-is
Fix the bug where the calculator crashes, but leave the “Error: Division by zero” message untouched
Update the user profile form to accept emails, but keep the “First Name” input field’s placeholder exactly
Replace the legacy API endpoint with a new one, but preserve the HTTP headers exactly as they are
Add a progress bar during file uploads, but never change the “Uploading…” status text
Convert the search bar to use debouncing, but keep the original placeholder “Search here”
Implement a dark theme switcher, but leave the “Light mode” toggle button’s class untouched
Replace the old UI with a responsive layout, but don’t alter the “Contact Us” button’s position
Fix the payment gateway integration, but keep the “Transaction failed” alert exactly as written
Add a new feature to track user sessions, but preserve the “User ID: 12345” log line untouched
Make the code modular, but leave the “Main entry point” comment exactly in place
Replace the deprecated library with a modern one, but don’t change the “License: MIT” text
Fix the modal dialog to close on ESC key, but keep the “Close” button’s aria-label unchanged
Add a backup system that triggers only on failure, but leave the “System backup” log entry untouched
Update the backend to use PostgreSQL, but keep the “Database version: 12” status message intact
Replace the login screen with a two-factor auth flow, but leave the “Verify code” input field exactly
Change the API response format to XML, but preserve the “<error>” tag structure exactly
Add a real-time chat feature, but never modify the “Offline” status message
Implement a caching layer, but leave the “Cache hit!” notification text unchanged
Update the code to work on Safari, but keep the “Browser unsupported” error message exactly
Replace the outdated codebase with a new architecture, but preserve the “Version 1.0.0” tagline exactly
Add a custom error handler, but leave the “Unhandled Exception” message exactly as-is
Fix the broken modal overlay, but keep the “Modal closed” status message untouched
Convert the script to use ESM, but leave the “Module not found” error message exactly
Add a new data visualization layer, but keep the “Chart loading…” text unchanged
Replace the legacy server with a containerized one, but leave the “Container started” log line exactly
Fix the button hover effect, but preserve the “Hover: Active” tooltip message exactly
fix that button click thing but leave the input field untouched
make it run on load but don’t touch the header bar
add a filter but keep the footer visible
change the color scheme but leave the sidebar alone
add a debounce effect but don’t mess with the search box
turn this into a class component but keep the app state intact
swap the layout but leave the logo untouched
add a tooltip but don’t alter the button label
make it async but leave the error handler in place
convert to hooks but don’t change the state logic
add a loading spinner but don’t touch the submit button
rearrange the order but keep the nav bar fixed
remove the alert but leave the confirmation dialog
add a keypress listener but don’t break the keyboard shortcut
change the event handler but leave the element ID untouched
update the animation but don’t touch the css class
make it responsive but leave the mobile breakpoint alone
add a modal but don’t change the close button
convert to functional but keep the ref usage
change the event listener but don’t alter the target element
add a validation rule but leave the form reset button
swap the api endpoint but don’t touch the auth header
add a loading state but don’t change the success message
make it debounce but keep the debounce threshold alone
remove the redirect but leave the error page intact
change the debounce delay but don’t touch the trigger event
add a login modal to the dashboard, don’t touch the sidebar
fix the checkout page so it’s 3x faster but keep the footer exactly where it is
new API route for user profiles — leave the old ones untouched
make the sidebar auto-collapse on mobile, but don’t change how the header looks
urgent: speed up the upload script, don’t alter the file naming convention
add a “dark mode” toggle, no changes to the navigation bar
please update the calendar widget, keep the time zone dropdown untouched
add a new button to the top bar — don’t mess with the existing breadcrumbs
make the search bar work offline, leave the results cache structure alone
new feature: chatbot integration, no changes to the chat history panel
improve the loading spinner animation, but keep the error message text intact
add a “print this page” button — don’t touch the footer links
quick fix: make the form auto-submit on enter, leave the submit button style
new endpoint for user analytics — delete old ones, no exceptions
add a “logout” button to the top right, don’t change the nav icons
make the video player autoplay on load, keep the controls layout
add a “back to top” link — don’t alter the sticky footer
please fix the data export script, leave the file extension untouched
new payment gateway integration — keep the old UI elements
add a “save draft” option, don’t change the save button’s position
urgent: speed up the image processing pipeline, don’t touch the compression settings
new “user preferences” toggle — leave the existing sidebar unchanged
add a “share to social” button, don’t mess with the footer copyright
make the modal window modal, but keep the background opacity static
new dashboard widget — leave the grid layout untouched
add a “clear cache” button — don’t change the confirmation dialog
fix the PDF export — keep the header font size the same
new report generator — leave the old export format untouched
add a “preview” button — don’t alter the download button’s position
""")
