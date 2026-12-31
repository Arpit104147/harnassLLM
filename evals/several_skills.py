"""Messages that need several skills, or say what they want in unusual words, to measure how well the app chooses.

One message per line: the skills that are needed, joined with `+`. `/` stands for "one of them", `-` for none, and
`(...)` for what may be there too. FIX is any of the skills that repair something.

The four collections of new messages were written before the app had seen them. At first sight, it got 65 of 100
completely right in version 0.8.6 and 84 of 100 in 0.8.7. Since then, they helped to repair mistakes.
"""

from __future__ import annotations


FIX = "wrong-result/debug-verify/still-broken/worked-before/works-sometimes"

SEVERAL_TASKS = """fix the login bug, add a dark mode and write tests | FIX+build-feature/interface+write-tests (many-tasks interface security-check)
refactor the order service and write tests for it | safe-edit+write-tests
add a search box and make it fast | build-feature+faster (interface)
write a readme and commit everything | write-docs+commit-and-release
fix the failing tests and push | fix-tests+commit-and-release
update the packages, then deploy | dependencies+ship-it
rename the user class to account and update the docs | safe-edit+write-docs
the checkout crashes when the cart is empty. also add paypal | FIX+use-library (build-feature)
1. change the title to My Shop 2. remove the unused css 3. commit | small-change+safe-edit+commit-and-release (many-tasks)
port the script to go and dockerize it | migrate-code+ship-it
add a comments table, an endpoint for it and a page that shows them | build-feature+database (interface many-tasks)
build a weather page with the openweather api and deploy it to vercel | web-and-games+use-library+ship-it
make the app faster and check it for security holes | faster+security-check
undo the last change and fix the bug in another way | undo-change+FIX
create a flask app with a login, a postgres database and a dockerfile | new-project+database+ship-it (security-check build-feature)
train a model on this csv and write a readme about the results | machine-learning+write-docs
solve two sum in python and write tests for it | algorithm+write-tests
make a snake game, add sound, add a high score and put it on github pages | web-and-games+ship-it (many-tasks)
the query is slow, add an index and explain what you did | faster+database
clean up this file, add type hints and write docstrings | safe-edit+write-docs (many-tasks)
fix the typo in the header, change the footer color and update the year | small-change (many-tasks interface)
add login with google, store the users in postgres and protect the admin page | use-library+database+security-check (build-feature many-tasks interface)
make a hospital management system in java with mysql and write the report | college-program (database write-docs)
resolve the merge conflict and run the tests | merge-conflict (fix-tests write-tests)
upgrade react to 19 and fix what breaks | dependencies/migrate-code (FIX)
scrape the prices every day, save them in sqlite and show a chart | script-and-data+database (build-feature many-tasks interface)
write a discord bot that posts the weather and add a dockerfile | new-project/use-library+ship-it (new-project use-library)
add tests for the parser and fix the bug with empty lines | write-tests+FIX
my snake game gets slow when the snake is long | faster+web-and-games
the query for the report takes 20 seconds, make it faster | faster+database
there is a bug in my tetris, the blocks overlap | FIX+web-and-games
my solution for two sum gets time limit exceeded | faster+algorithm
add login with google | build-feature+use-library (security-check)
add a contact form that sends an email with sendgrid | build-feature+use-library (interface)
add a comments table and show the comments under the post | build-feature+database (interface)
create a rest api with postgres for a library | new-project+database
my training is very slow, one epoch takes an hour | faster+machine-learning
the sql query returns every order twice | FIX+database
the model predicts only one class since the last change | FIX+machine-learning
1. fix the typo in the header 2. add a search 3. update the readme | many-tasks (small-change build-feature write-docs interface)
ask me a few questions first and then build a website for my shop | ask-first+web-and-games
ask me first, then train a model on this data | ask-first+machine-learning
the canvas in my game stays black | FIX+web-and-games
the cube in three.js does not rotate | FIX+web-and-games
my accuracy is stuck at 10 percent, something is wrong | FIX+machine-learning
the game runs at 10 fps with 500 bullets | faster+web-and-games
give me a prompt that says: build a chess game, add tests and deploy it to vercel | prompt-creator
write a prompt for claude code to fix the login bug, add a dark mode and write tests | prompt-creator
1. build a snake game 2. add a high score 3. deploy it. turn this list into a prompt for cursor | prompt-creator
make a prompt for an agent: refactor the parser, write docs and commit | prompt-creator
fix the login bug and then give me a prompt for writing the docs | FIX+prompt-creator
build a chess game, then write a prompt that explains how to extend it | web-and-games+prompt-creator (new-project)
loading 100000 rows from postgres is slow | faster+database
add payments with stripe to the checkout | build-feature+use-library
add a dark mode switch to the settings page | build-feature+interface
add password reset and hash the passwords safely | security-check (build-feature)
create an express app with mongodb | new-project+database
port the app from sqlite to postgres | migrate-code (database)
the insert into the orders table fails with a foreign key error | FIX+database
where is the login handled and who calls it | repo-explore
add a wishlist to the shop | build-feature
change the title of the game | small-change (web-and-games)
rename getUser to fetchUser everywhere | safe-edit
explain how the payment works | repo-explore
make a plan for adding teams, no code yet | plan-task
write unit tests for the date parser | write-tests
make a flappy bird clone | web-and-games
what is a closure | -
thanks, looks good | -
review my last changes | review-changes
fix the typo in the title | small-change (interface)
implement merge sort | algorithm
make the header sticky | interface/small-change (build-feature)
the app crashes when i press save | FIX
set up a new django project | new-project
"""

NEW_MESSAGES = """
write a program to find the second largest number in an array in c | algorithm/college-program
make a website for selling old books | web-and-games/new-project
how do i run this project | repo-explore/fix-build
there is an error in line 40, please correct it | FIX
add a forgot password page that sends a mail | build-feature (interface security-check use-library)
my teacher says the code must use functions, change it | safe-edit (college-program)
why does the sidebar jump when i scroll | FIX/interface (interface)
create a quiz app for android with kotlin | new-project
convert my jupyter notebook to a python script | migrate-code/script-and-data (machine-learning)
the login takes forever when many users are online | faster
build a ludo game | web-and-games
write a sql query that shows the second highest salary | database
make a multiplayer quiz with websockets and node | new-project/web-and-games (use-library)
clean the dataset and train a random forest | machine-learning (script-and-data)
add a loading animation | interface/build-feature (build-feature interface)
the app works but the code is one giant file | safe-edit
check if my sorting function is correct | review-changes/write-tests/algorithm (algorithm)
git says my branch has conflicts with main | merge-conflict
make a bill calculator for a restaurant in python for my lab | college-program
detect spam mails using machine learning in python | machine-learning
the unit tests pass locally but fail on github | fix-tests/works-sometimes/fix-build
speed up the homepage and add lazy loading for the pictures | faster (build-feature interface)
write the api docs and deploy everything on render | write-docs+ship-it
add a cart to the shop, save it in the database and write tests | build-feature+database+write-tests (many-tasks interface)
i get a cors error when the frontend calls the backend | FIX (use-library)
solve the n queens problem for n = 8 and print the boards | algorithm
make the navbar stick to the top | interface/small-change
remove the test user from the code | small-change/safe-edit (security-check)
implement a rate limiter for our api | build-feature/security-check (use-library build-feature)
make a 2d platformer with three levels and a boss | web-and-games
the score is not saved after closing the browser | FIX (web-and-games build-feature database)
show me where the tokens are checked | repo-explore
refactor the user module, then review it once more | safe-edit (review-changes)
write a script that sends me an email if the site is down | script-and-data (use-library)
create a portfolio with my projects and put it online with github pages | web-and-games+ship-it
update numpy, the new version has a security fix | dependencies (security-check)
ask me what you need to know and then build a booking site | ask-first (web-and-games)
my flask app returns the html as plain text | FIX
give me the code for bfs in java | algorithm
make an android game like flappy bird | new-project/web-and-games
good job | -
yes | -
which file do i have to open first | repo-explore
add type hints and docstrings to utils.py | safe-edit/write-docs (safe-edit write-docs)
the payment fails on weekends only | FIX
it worked with python 3.11 but not with 3.13 | FIX/dependencies/fix-build (dependencies)
build a crud app with react, express and mongodb | new-project (database use-library)
train a model to recognise plants, then make a small web page where i can upload a photo | machine-learning (web-and-games build-feature interface)
fix the spelling mistakes in the menu and commit | small-change+commit-and-release (interface)
make a plan for moving our app to the cloud | plan-task
the table is too wide on my phone | interface
find and remove duplicate customers in the database | database
please look at my pull request | review-changes
compress all images in the assets folder | script-and-data
write a python program to print a pattern of stars | college-program/algorithm
the docker container exits immediately | fix-build/ship-it/FIX (ship-it)
add sign in with apple | use-library/build-feature (build-feature security-check)
make my chess engine think faster | faster (web-and-games algorithm)
why is the accuracy lower on the validation set | machine-learning (FIX)
undo everything you did today | undo-change
convert the callbacks to promises | safe-edit/migrate-code
create a digital clock in java swing | college-program/new-project
store the chat history in redis instead of memory | use-library/database/build-feature/migrate-code (database use-library)
the second page of the list is always empty | FIX (database)
write integration tests for the booking api and fix what you find | write-tests (FIX)
make it possible to pay with upi | build-feature/use-library (use-library)
add a leaderboard to the game and make the enemies smarter | build-feature (web-and-games)
rename the project to sunshine | safe-edit/small-change
how can i make this code shorter | safe-edit
we need a backup of the database every night | database/script-and-data (ship-it script-and-data)
publish the package on npm | ship-it/commit-and-release
write a story generator with a small transformer | machine-learning
make a simulation of a solar eclipse | web-and-games
port my tkinter app to the web | migrate-code (web-and-games)
the build is broken after i updated node | fix-build/worked-before/dependencies
i want to learn recursion | - (algorithm)
create a hospital database with five tables and sample data | database/college-program
set the background to dark blue | small-change/interface
make a script that checks my grades from a csv and prints the average | script-and-data
the emails end up in spam | FIX (use-library)
first explain the code, then tell me how to improve it | repo-explore/review-changes/plan-task
prevent double bookings | build-feature/database/security-check/FIX (database)
add keyboard shortcuts and a help page that lists them | build-feature (interface write-docs)
my loss is nan | machine-learning/FIX (machine-learning)
find the bug in this binary search | FIX/review-changes (algorithm)
write a compiler for a small language in c++ | new-project/college-program/algorithm
is there any dead code in this repo | safe-edit/repo-explore/review-changes
make a docker image and push it to docker hub | ship-it (commit-and-release)
the game should run on my phone too, so make the buttons bigger | interface/build-feature (web-and-games small-change)
add logging to all functions | build-feature/safe-edit
show the weather for my city on the homepage | build-feature/use-library (use-library interface)
scan the code for passwords | security-check
make tests, docs and a release | write-tests+write-docs+commit-and-release/ship-it (many-tasks)
i think the total is wrong when there is a discount | FIX
build a stock price predictor with lstm and show the result in a web page | machine-learning (web-and-games build-feature interface)
merge two sorted arrays without extra space | algorithm
make a bus reservation system in c | college-program
let admins ban users | build-feature (security-check database)
the font looks ugly, pick a better one | interface
create a snake game and explain the code to me | web-and-games
delete all node_modules folders on my disk | script-and-data
add a migration that splits the name into first and last name | database
the site is slow and ugly | faster/interface (interface)
hello | -
thank you so much | -
my project is due tomorrow and the login gives error 401 | FIX (security-check)
make a coffee shop website with a gallery and a map | web-and-games (use-library)
print all prime numbers between 1 and 1000 | algorithm/college-program
i cant install the requirements, pip says no matching distribution | fix-build/dependencies
the bird falls too fast, make gravity weaker | small-change/FIX (web-and-games)
add a search bar, a filter by price and a wishlist | build-feature (many-tasks interface)
write a java program for matrix multiplication | algorithm/college-program
what does the main function do | repo-explore
use the github api to show my repos on my page | use-library/build-feature (web-and-games build-feature interface)
the tests take ten minutes, can you make them quicker | faster (fix-tests)
create an employee table and insert ten rows | database
refactor the api calls into a service class and add tests | safe-edit+write-tests
make a gif from these pngs with python | script-and-data
write a decision tree classifier from scratch | machine-learning
the page looks fine on my laptop but broken on my phone | interface/FIX (interface)
i want a small tool that renames my music files | script-and-data/new-project
please add a delete button to every comment | build-feature (interface)
fix all warnings in the console | FIX/safe-edit
make the code follow pep8 | safe-edit
deploy my flask app to pythonanywhere | ship-it
explain line by line what this script does | repo-explore
the car goes backwards when i press up | FIX (web-and-games)
write a c program to reverse a string without strrev | algorithm/college-program
add an ai opponent to my tic tac toe | build-feature/web-and-games (web-and-games algorithm)
bump all dependencies and make sure the tests still pass | dependencies (fix-tests write-tests)
where is the css for the footer | repo-explore
give the navbar a glass effect | interface/small-change
our users table has no index on email, please add one | database
write a changelog for version 2 | commit-and-release/write-docs
can you make the dashboard load quicker and look cleaner | faster/interface (interface faster)
create a hangman game in c for my assignment | college-program/web-and-games
predict the winner of a football match from old results | machine-learning
validate the phone number before saving | build-feature/small-change/security-check
i pushed my secret key to github, help | security-check
the last commit broke the search, find out why | worked-before/FIX
make a node script that downloads a youtube playlist | script-and-data/new-project/use-library (use-library)
add a readme, a license and a gitignore | write-docs (many-tasks new-project commit-and-release)
do you think this is well written | review-changes
remove the ads section from the page | small-change/safe-edit (interface web-and-games)
make a browser extension that counts my open tabs | new-project
the output has a trailing comma | FIX
implement a stack using a linked list | algorithm
write a query to find customers without orders | database
move the config into environment variables | safe-edit/ship-it/small-change/build-feature (security-check)
set up a django project with postgres and docker | new-project+database+ship-it
the cnn needs an hour per epoch, how can i speed it up | faster/machine-learning (machine-learning faster)
create an online exam website for my college project | web-and-games/college-program
sort this list of dictionaries by date | algorithm/script-and-data/small-change/build-feature
add email verification to the signup | build-feature (security-check use-library)
i changed nothing and suddenly it does not start anymore | worked-before/FIX
make a 3d chess board with three.js | web-and-games
clean up the repo, update the readme and open a pull request | safe-edit+write-docs+commit-and-release (many-tasks)
show a message when the cart is empty | build-feature/small-change/interface (interface)
the regex does not match umlauts | FIX/script-and-data (script-and-data)
write a function that checks if a year is a leap year | algorithm/build-feature/college-program
switch the project to typescript | migrate-code
is my api safe against brute force | security-check
make the hero section bigger and center the title | interface/small-change (small-change)
train a sentiment model and compare three algorithms | machine-learning
why do we have two config files | repo-explore
build a to do app in flutter | new-project
random crashes in the video player | FIX
write tests for the edge cases of parse_date | write-tests
turn my excel sheet into a small web app | web-and-games/script-and-data/new-project (script-and-data)
add pagination and sorting to the products table | build-feature (interface database)
make a login form with validation in html and js | web-and-games/interface/build-feature
the button is there but clicking does nothing | FIX
simulate a dice game and plot the results in python | script-and-data/college-program/algorithm/new-project (script-and-data)
translate the comments to english | write-docs/safe-edit/small-change
revert the color change | undo-change
find the longest word in a sentence, java | algorithm/college-program
the api key is hardcoded, move it to a .env file | security-check/safe-edit (safe-edit)
make my portfolio load under one second | faster (web-and-games)
i need a rest api for a todo list with jwt login | new-project (security-check use-library)
write a guide for new contributors | write-docs
bus driver simulator with traffic lights in the browser | web-and-games
make an app that reminds my mother to take her pills | new-project/web-and-games
add a unique constraint so that emails cannot repeat | database
the merge went wrong, there are arrows in the file | merge-conflict
can you double check the discount logic | review-changes
my knn gives 33 percent on three classes | machine-learning/FIX (machine-learning)
write the sql for a library with books, members and loans | database (college-program)
make the bot answer in german | small-change/build-feature
change the api base url to the new server | small-change (ship-it)
convert this css to tailwind | migrate-code (interface use-library)
do a security review and write down the findings | security-check (write-docs review-changes)
the chart has no axis labels, add them and make it wider | interface/build-feature (small-change interface)
implement undo and redo in the editor | build-feature
why did you delete that file | repo-explore/undo-change/-
split the invoice into two pages when it is too long | build-feature
create a sudoku solver with a nice interface | web-and-games/algorithm (algorithm)
give me a quick prototype of a chat app | new-project/web-and-games
i finished the feature, please commit and push it | commit-and-release
three things: dark mode, a better logo and faster search | many-tasks (build-feature interface faster)
make the enemies follow the player | build-feature (web-and-games)
is redis better than memcached for this | -/plan-task/repo-explore/use-library
nice, that worked | -
no | -
whats next | -/plan-task
bye | -
make a cricket scoreboard page for our college match | web-and-games/college-program
the pdf export cuts off the last line | FIX
write a program for binary to octal conversion in c | algorithm/college-program
can you add a chart that shows sales per month | build-feature/interface (interface database)
my code gives a segmentation fault on large inputs | FIX (algorithm)
install tailwind and restyle the login page | use-library/interface/dependencies (interface use-library dependencies)
which function draws the enemies | repo-explore
make an html email template for our newsletter | web-and-games/interface/build-feature
port the backend from express to fastapi | migrate-code
i want to detect potholes from road pictures | machine-learning
save the highscore in the browser | build-feature (web-and-games)
check this file for memory leaks | review-changes/faster/security-check/FIX
create a student portal with login for admin and students | new-project/college-program/web-and-games (security-check database)
the dropdown is hidden behind the video | FIX/interface (interface)
write a script to scrape job offers and store them in csv | script-and-data
remove the splash screen | small-change/safe-edit (interface)
find the first missing positive number in an array | algorithm
make the search case insensitive | small-change/build-feature
update the changelog and tag version 1.4 | commit-and-release (write-docs)
please make a memory game with emojis | web-and-games
how is the price with tax calculated here | repo-explore
split main.py into modules | safe-edit
the ci job is red because of a lint error | fix-build
our server needs https | ship-it (security-check)
write docs for the public functions and commit | write-docs+commit-and-release
add a column for the birth date and show it in the profile | database/build-feature (database build-feature interface)
the bfs does not find the shortest path | FIX (algorithm)
make a quiz about planets for children in the browser | web-and-games
use a random forest to predict exam results | machine-learning
fix the double scrollbar and make the header smaller | FIX/interface/small-change (interface small-change)
plan the steps for adding chat to the app, dont write code | plan-task
the numbers in the invoice do not add up | FIX
create a simple blog with django | new-project (web-and-games)
is this query vulnerable | security-check (database)
explain the difference between tcp and udp | -
write a readme and a dockerfile | write-docs+ship-it
turn the class into plain functions | safe-edit
add an endpoint that returns the weather and cache the result | build-feature (use-library faster)
my git push is rejected | merge-conflict/fix-build/FIX/commit-and-release
implement quicksort and test it with random lists | algorithm (write-tests)
create an animated birthday card for my sister | web-and-games
the website is not reachable since the deploy | worked-before/ship-it/FIX (ship-it)
make a parking lot management program in python | college-program
allow uploading more than one picture at once | build-feature
use sqlite instead of json files | database/migrate-code (migrate-code)
the login form should have rounded inputs and a blue button | interface/small-change (small-change)
write a unit test for the tax function and fix it if it fails | write-tests (FIX fix-tests)
i need a script that merges two excel sheets by id | script-and-data
undo the refactoring | undo-change
simulate a pendulum on a canvas | web-and-games
why does the app need so much ram | faster/repo-explore/FIX
could you go over my solution for the assignment | review-changes
add razorpay to the donation page | use-library/build-feature (build-feature interface)
the game over screen appears too early | FIX (web-and-games)
write a c++ class for complex numbers with operator overloading | college-program/algorithm/build-feature
get rid of lodash | dependencies/safe-edit
make the training stop when the loss does not improve | machine-learning (build-feature)
two players should be able to play against each other online | build-feature (web-and-games use-library)
clean this csv and draw a bar chart | script-and-data
build a landing page and deploy it on netlify | web-and-games+ship-it
rename the button to continue and make it green | small-change (interface safe-edit)
the api is slow and sometimes returns 502 | faster/works-sometimes/FIX (faster)
set up github actions that run the tests | ship-it/fix-tests/write-tests
write a java program that uses jdbc to list all employees | college-program (database)
i forgot how to start this | repo-explore/-
give the project a proper folder structure | safe-edit
validate the email in the form | build-feature/small-change (interface)
the tests are green but the feature does not work | FIX (write-tests)
make a tank battle game for two players | web-and-games
translate the app into tamil | build-feature/migrate-code
look for places where the password is logged | security-check
this is taking too long, optimise it | faster
delete the old customers table | database (small-change)
write a poem generator as a web page | web-and-games
what are the open todos in the code | repo-explore
create a spam filter with naive bayes for my ml lab | machine-learning/college-program
perfect | -
ok do that | -
why | -/repo-explore
can we talk about something else | -
make a page that lists upcoming concerts | web-and-games/build-feature (interface)
my function returns none and i dont know why | FIX
write a program that finds the gcd of two numbers in c++ | algorithm/college-program
the sidebar covers half of the text on small phones | interface/FIX (interface)
create a chess clock in the browser | web-and-games
replace axios with fetch | dependencies/safe-edit/migrate-code/use-library
add a remember me checkbox to the login | build-feature (interface security-check)
how are passwords stored in this app | repo-explore/security-check (security-check)
train a network that recognises my handwriting | machine-learning
the app needs 40 seconds to start since the last update | faster/worked-before (faster worked-before)
make a menu driven bank program in python with file storage | college-program
write tests and docs for the date helper | write-tests+write-docs
the second player cannot move | FIX (web-and-games)
move all texts to one language file | safe-edit/build-feature
give me sql that shows the best customer of each month | database
convert this c program to python | migrate-code
the docker build stops at step 5 | fix-build (ship-it)
make the snake turn around at the walls | build-feature/small-change (web-and-games)
i need a python script that sorts my downloads by file type | script-and-data
longest increasing path in a matrix | algorithm
ask me about my idea before you begin | ask-first
can you see why the cart is emptied after login | FIX/repo-explore
put a google map on the contact page | use-library/build-feature (build-feature interface use-library)
clean up the css and make the page responsive | safe-edit+interface
hide the api keys and rotate the old ones | security-check
review the last three commits | review-changes
add three new levels, a pause key and music | build-feature (many-tasks web-and-games)
commit with a good message | commit-and-release
build an online store with cart, payment and admin area | new-project/web-and-games (use-library security-check database)
the training crashes with cuda out of memory | machine-learning/FIX (machine-learning)
use the new york times api to show headlines | use-library/build-feature (web-and-games build-feature)
write a shell script that restarts the server when it is down | script-and-data/ship-it
the colors are too bright, use softer ones | interface/small-change
what would you change in this code | review-changes/plan-task
make a rubiks cube that i can turn with the mouse | web-and-games
why are there two versions of the header | repo-explore
delete the function that nobody uses | safe-edit/small-change
fix the memory leak in the worker | faster/FIX
set the title from the config instead of hardcoding it | small-change/safe-edit/build-feature
add a foreign key from orders to customers | database
my friend cannot open the app on windows 7 | FIX/ship-it/fix-build
make a power point from this markdown file | script-and-data
go back one step | undo-change
predict tomorrows temperature with past data | machine-learning
write a guide how to use the command line tool | write-docs
our logo is blurry in the header | interface/FIX (interface)
implement a hash map without the standard library | algorithm
this answer is wrong, look at it again | still-broken/FIX
the sum in the footer changes every time i reload | FIX
make the export faster and add a progress bar | faster+build-feature/interface (interface)
make an endpoint for uploading avatars | build-feature
upgrade to python 3.14 and run the tests | dependencies/migrate-code (fix-tests write-tests)
write a small library system for my school in java with gui | college-program
create a github action for releases | ship-it/commit-and-release
let the bot remember earlier messages | build-feature
a landing page for a dentist with an appointment form | web-and-games
remove duplicates from a sorted linked list | algorithm
draw a floor plan editor on a canvas | web-and-games
explain this regex to me | repo-explore/-
add indexes where they help | database
the footer should stay at the bottom | interface
merge my branch into main without breaking anything | merge-conflict/commit-and-release
is everything in the readme still correct | write-docs/review-changes
make the ai stronger on hard mode | build-feature/small-change (web-and-games algorithm)
some images do not load | FIX
write a simulation of a bank queue in c for my os class | college-program/algorithm
collect the prices of three shops in one table every morning | script-and-data
i want to build an app but i am not sure what it needs | ask-first/plan-task/new-project
add input checks to the form and show errors in red | build-feature/interface (interface security-check)
the login page should remember the last user | build-feature (interface security-check)
save the settings in a json file | build-feature
i get different results on every run | works-sometimes/FIX
scale the server for black friday | ship-it/faster/plan-task
make it pretty | interface
cool thanks | -
stop | -
which one is better | -/plan-task/review-changes
good night | -
who are you | -
let us continue tomorrow | -
"""


def read(lines: str) -> list[tuple[str, list[set[str]], set[str]]]:
    """Return each message with the skills it needs, and with those that may be there too."""
    found = []
    for line in lines.strip().splitlines():
        text, wanted = line.replace("FIX", FIX).rsplit(" | ", 1)
        needed, _, others = wanted.partition(" (")
        may = {name for part in others.rstrip(")").split() for name in part.split("/")}
        found.append((text, [set(part.split("/")) for part in needed.strip().split("+")], may))
    return found


def is_right(chosen: list[str], needed: list[set[str]], may: set[str]) -> bool:
    """Tell whether everything needed is there, once, and nothing else."""
    if not chosen:
        return all("-" in part for part in needed)
    one_too_many = any(len([c for c in chosen if c in part and c not in may]) > 1 for part in needed)
    allowed = may.union(*needed)
    return not one_too_many and set(chosen) <= allowed and all("-" in part or part & set(chosen) for part in needed)
