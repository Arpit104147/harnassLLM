"""Things that always happen in the same order: talks between computers, circles in nature, and ways through states.

A script begins with its name, the words people use for it, and who takes part, each with a picture. Every
other line is one step: who, to whom, what is said or done, a headline, and one or two sentences.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from typing import Any

from harnass.engine.animation_board import WIDTH, Board, Lanes, wrap
from harnass.engine.animation_methods.base import METHODS, Ask, Method


# Between lanes. A line `Name: words` is something that one of them does, and `>x` is a message that gets lost
_TALKS = r"""
# TCP three-way handshake | tcp (?:3|three)[- ]way handshake|(?:3|three)[- ]way handshake|tcp (?:handshake|connection(?: establishment)?)|syn,? syn[- ]ack,? ack | Client/laptop, Server/server
Client > Server: SYN, number 100 | May I talk to you? | The client asks for a connection, and says with which number it begins to count.
Server > Client: SYN + ACK, number 300, expects 101 | Yes, and may I? | The server says yes to 100 by asking for 101. At the same time it tells its own number.
Client > Server: ACK, expects 301 | Yes, too | Now both know that the other one can send and receive.
Client > Server: data | The talk begins | Only now real data is sent. Every byte is counted, so nothing can get lost without being noticed.

# TCP connection close | tcp (?:connection )?(?:close|termination|teardown)|(?:4|four)[- ]way handshake | Client/laptop, Server/server
Client > Server: FIN | I am done | The client has nothing more to send, and says so.
Server > Client: ACK | Understood | The server confirms it. It may still have something to send.
Server > Client: FIN | Now I am done, too | When its last data is sent, the server says goodbye as well.
Client > Server: ACK | Goodbye | The client confirms it, waits a little in case something got lost, and closes the connection.

# DNS lookup | dns(?: lookups?| resolution| works?| server| query)*|domain name system|how (?:a )?domain names? | Browser/laptop, Resolver/router, Root/server, .com/server, example.com/server
Browser > Resolver: where is www.example.com? | People like names | Computers need a number, the IP address. The browser asks the resolver of the internet provider.
Resolver > Root: www.example.com? | Ask at the top | If the resolver does not know it, it asks one of the root servers.
Root > Resolver: ask .com | One step further | The root does not know the page, but it knows who is responsible for .com.
Resolver > .com: www.example.com? | Ask .com | The same question goes to the servers for .com.
.com > Resolver: ask example.com | And further | They know the server that is responsible for example.com.
Resolver > example.com: www.example.com? | The right place | This one knows all names of the page.
example.com > Resolver: 93.184.215.14 | The answer | It answers with the number.
Resolver > Browser: 93.184.215.14 | Now it can begin | The browser can open the page. All of them remember the answer for a while, so the next time is much faster.

# HTTP request | http(?: request(?: and response)?| protocol| request response cycle)?|http (?:methods|get|post)|(?:how|when) (?:a )?(?:web ?sites?|web ?pages?) (?:loads?|opens?)|how (?:browsers?|the web) works?|client[- ]server(?: model| architecture| communication)? | Browser/laptop, Server/server
Browser > Server: GET /index.html | One question | The browser asks for a page. GET means: give me something.
Server: finds the file | The server looks | The server looks for the page, or builds it from a database.
Server > Browser: 200 OK + page | One answer | 200 means that everything is fine. 404 would mean: there is no such page.
Browser: reads the page | More is needed | The browser reads the page, and sees that it needs pictures, styles and programs.
Browser > Server: GET /photo.jpg | Ask again | For each of them it asks once more.
Server > Browser: 200 OK + photo | Piece by piece | So one page often needs dozens of questions and answers.
Browser > Server: POST /login | Sending something | With POST the browser sends data, such as what you typed into a form.

# TLS handshake | (?:tls|ssl|https)(?: handshake| encryption| connection| works?| certificates?)*|ssl[/ ]tls|digital certificates? | Browser/laptop, Server/server
Browser > Server: hello, I know these ciphers | Hello | The browser says which kinds of encryption it knows, and sends its half of a key.
Server > Browser: certificate + my half of the key | Who I am | The server shows its certificate. A trusted company has signed it, so nobody can pretend to be this server.
Browser: checks the certificate | Is it real? | The browser checks the signature, the name and the date. If something is wrong, it warns you.
Browser: makes the secret key | The same secret | From both halves, the browser calculates a secret key. The server calculates the same one.
Browser > Server: finished (encrypted) | Locked | From here on everything is locked with this key. Nobody on the way can read it.
Server > Browser: page (encrypted) | Safe talk | The lock in the address bar shows that this has worked.

# DHCP | dhcp(?: process| dora| server| protocol)*|dora process|how (?:a )?(?:computers?|devices?|phones?) gets? an ip(?: address)? | New laptop/laptop, DHCP server/router
New laptop > DHCP server: Discover: is anybody there? | No address yet | A new device has no address. So it calls out to everybody in the network.
DHCP server > New laptop: Offer: take 192.168.1.23 | An offer | The router answers, and offers a free address.
New laptop > DHCP server: Request: yes, I want this one | Yes, please | The laptop says which offer it takes. There could be more than one.
DHCP server > New laptop: Ack: it is yours for 24 hours | It is yours | The router writes it down. After some time, the laptop has to ask again.

# ARP | arp(?: protocol| table| request)*|address resolution protocol | Laptop A/laptop, All others/group, Laptop B/laptop
Laptop A > All others: who has 192.168.1.7? | I only know the number | In a local network, data is delivered by the hardware address, the MAC. A asks everybody.
All others: that is not me | Most keep quiet | Everyone hears the question, but only one feels addressed.
Laptop B > Laptop A: me, my MAC is 4C:32:75:… | It is me | B answers, and only to A.
Laptop A: remembers it | Written down | A keeps the answer in a small table, so it does not have to ask every time.
Laptop A > Laptop B: data | Now it can send | From now on, A sends its data straight to B.

# Stop-and-wait | stop[- ]and[- ]wait(?: arq| protocol)* | Sender/laptop, Receiver/server
Sender > Receiver: frame 0 | One at a time | The sender sends one frame, and waits for the answer.
Receiver > Sender: ACK 1 | Got it | The receiver says which one it wants next.
Sender >x Receiver: frame 1 | Lost! | This one gets lost on the way. The receiver knows nothing about it.
Sender: waits, then the time is over | The clock runs | No answer comes. After a while the sender thinks: something went wrong.
Sender > Receiver: frame 1 again | Once more | It sends the same frame again.
Receiver > Sender: ACK 0 | All is well | Simple and safe, but slow: most of the time, both are only waiting.

# Go-Back-N | go[- ]back[- ]n(?: arq| protocol)* | Sender/laptop, Receiver/server
Sender > Receiver: frame 0 | Several at once | The sender may send three frames without waiting for an answer. This is its window.
Sender >x Receiver: frame 1 | One gets lost | Frame 1 does not arrive.
Sender > Receiver: frame 2 | But 2 arrives | The receiver gets frame 2, although it waits for frame 1.
Receiver: throws 2 away | Not in order | It only takes frames in order, so it throws away frame 2.
Receiver > Sender: ACK 1 | I still want 1 | It tells the sender which one it is waiting for.
Sender: time is over | Go back | The sender goes back to frame 1, and sends everything again from there.
Sender > Receiver: frame 1 again | Once more | Frame 1 comes again …
Sender > Receiver: frame 2 again | And this one, too | … and frame 2 as well, although it had arrived once. Easy for the receiver, but some work is done twice.

# Selective repeat | selective[- ]repeat(?: arq| protocol)* | Sender/laptop, Receiver/server
Sender > Receiver: frame 0 | Several at once | The sender may send several frames without waiting.
Sender >x Receiver: frame 1 | One gets lost | Frame 1 does not arrive.
Sender > Receiver: frame 2 | 2 arrives early | Frame 2 comes, although frame 1 is missing.
Receiver: keeps 2 for later | Keep it | The receiver does not throw it away, but keeps it.
Receiver > Sender: ACK 2, but 1 is missing | Only 1 is missing | It says exactly which one is missing.
Sender > Receiver: frame 1 again | Only this one | Only the lost frame is sent again.
Receiver: 0, 1, 2 in order | Complete | Now everything is there. Nothing was sent twice without need, but both sides need more memory.

# E-mail | (?:smtp|imap|pop3)(?: protocol)?|how (?:an? )?e?-?mails? (?:is |are |gets? )?(?:works?|sent|delivered|travels?)|e?-?mail (?:delivery|sending|protocol) | You/user, Your mail server/server, Other mail server/server, Friend/user
You > Your mail server: SMTP: please send this | Press send | Your program gives the mail to the server of your provider.
Your mail server: asks DNS for the address | Where to? | The part after the @ says which server is responsible. DNS knows its address.
Your mail server > Other mail server: SMTP: a mail for you | Over the internet | Your server hands the mail over to the other one.
Other mail server: checks for spam | Friend or spam? | It checks who has sent it, and puts it into the mailbox.
Friend > Other mail server: IMAP: anything new? | Looking into the mailbox | The mail waits there until your friend looks.
Other mail server > Friend: your mail | It is there | Now it can be read. Often all this takes less than two seconds.

# Sign in with OAuth | o ?auth(?: ?2(?:\.0)?)?(?: flow| login| authentication)*|(?:sign|log) ?in with (?:google|github|facebook) | You/user, New app/phone, Google/shield
You > New app: sign in with Google | No new password | You want to use a new app, but give it no password.
New app > Google: this person wants to sign in | To Google | The app sends you over to Google.
You > Google: password + yes, allow it | Only Google sees it | You sign in at Google, and allow what the app may know. The app never sees your password.
Google > New app: a code | A code, not the password | Google gives the app a code that is only good for a short time.
New app > Google: code + my own secret | Swap it | The app shows the code and its own secret, which proves who it is.
Google > New app: token | The key card | It gets a token. It opens only what you have allowed, and you can take it back at any time.

# UPI payment | upi(?: payments?| transactions?| works?)*|(?:google|phone) ?pay(?: payment)?|bhim | You/user, Your app/phone, NPCI/router, Your bank/bank, Shop's bank/bank
You > Your app: scan the code, ₹50 | Scan and pay | The code of the shop holds its UPI address, such as shop@bank.
Your app: asks for your PIN | Only you know it | You type your UPI PIN. It is locked at once, and not even the app can read it.
Your app > NPCI: pay ₹50 to shop@bank | The switch | NPCI runs UPI. It finds out which banks belong to both addresses.
NPCI > Your bank: take ₹50 | Take it away | Your bank checks the PIN and your money, and takes away ₹50.
NPCI > Shop's bank: add ₹50 | Put it there | Then the bank of the shop adds ₹50 to its account.
Shop's bank > NPCI: done | It has arrived | Only when both banks have said yes, the payment counts.
NPCI > Your app: paid | Paid | You see the green tick, and the shop hears it. Everything took a few seconds.

# Card payment | (?:credit|debit) card (?:payments?|transactions?|works?)|card payments?|payment gateways? | You/user, Shop/shop, Card network/network, Your bank/bank
You > Shop: card or phone | Tap | The chip in your card makes a code that is good for this one payment only.
Shop > Card network: ₹500, is that fine? | A question | The machine asks the network, such as Visa or RuPay.
Card network > Your bank: ₹500 for this card? | To your bank | The network knows which bank has given out the card.
Your bank: checks money and fraud | A quick check | Is there enough money? Does it look like you? This takes less than a second.
Your bank > Card network: yes | Yes | The bank says yes, and keeps the money aside.
Card network > Shop: approved | Approved | You can take your things. The money itself arrives a day or two later.

# Login with a token (JWT) | jwt(?: tokens?| authentication| auth)*|json web tokens?|token[- ]based (?:authentication|login) | App/phone, Server/server
App > Server: name + password | Once only | You sign in with your name and password.
Server: checks it, signs a token | A signed note | The server writes a note: this is Asha, until 6 pm. Then it signs the note with a secret.
Server > App: token | Take this | The app keeps the token.
App > Server: my orders + token | Show it every time | With every question, the app shows the token. No password is needed any more.
Server: checks the signature | Is it real? | If somebody changed a single letter, the signature does not fit. The server has to look up nothing.
Server > App: your orders | Let in | So any server can check it, even if it has never seen you before.

# Cookies and sessions | (?:http |browser )?cookies?(?: and sessions?)?|session[- ](?:based )?(?:login|authentication|cookies?|management) | Browser/laptop, Server/server
Browser > Server: name + password | Sign in | You sign in once.
Server: writes down session 7F3A | A number | The server remembers: whoever has the number 7F3A is Asha.
Server > Browser: cookie: 7F3A | The cookie | The browser gets this number as a cookie. It is only a small text.
Browser > Server: my basket + cookie 7F3A | Every time | The browser sends it along with every question, by itself.
Server > Browser: your basket | I know you | So the server knows who asks, although every request stands for itself.

# WebSocket | web ?sockets?(?: connection| protocol| handshake)*|real[- ]?time (?:chat|updates?)|how chat apps? | Browser/laptop, Server/server
Browser > Server: GET, please upgrade | It begins with HTTP | The browser asks: may we switch to something faster?
Server > Browser: 101, switching | Switched | The server agrees. The line now stays open.
Server > Browser: new message for you | Without being asked | Now the server can send something whenever it wants. With HTTP, the browser would have to ask again and again.
Browser > Server: my answer | Both ways | The browser can send at any time, too.
Server > Browser: another message | Good for chats | Chats, games and share prices use this.

# Publish and subscribe | mqtt|pub(?:lish)?[- /]?(?:and )?sub(?:scribe)?(?: pattern| model)?|message (?:queue|broker)s?|kafka | Sensor/thermometer, Broker/router, Phone/phone, Heater/fire
Phone > Broker: I want: home/temperature | I am interested | The phone tells the broker which topic it wants to hear about.
Heater > Broker: I want it, too | One more | The heater also wants to know. They do not know each other.
Sensor > Broker: home/temperature = 17 | News | The sensor only tells the broker. It does not know who is listening.
Broker > Phone: 17 | Passed on | The broker sends it to everybody who wanted it.
Broker > Heater: 17 | To all of them | New listeners can come at any time, and the sensor does not have to be changed.
Heater: starts heating | They act | Smart homes, cars and big websites are built like this.

# Two-phase commit | (?:two|2)[- ]phase commit(?: protocol)?|2pc|distributed transactions? | Leader/server, Bank A/bank, Bank B/bank
Leader > Bank A: can you take away ₹100? | Phase 1: ask | A payment touches two databases. Either both do it, or none of them.
Leader > Bank B: can you add ₹100? | Ask everybody | Nothing is changed yet. The leader only asks.
Bank A > Leader: yes, I am ready | A is ready | A promises that it can do it, and keeps the row locked.
Bank B > Leader: yes, I am ready | B is ready | If only one said no, the leader would call everything off.
Leader > Bank A: do it | Phase 2: do it | All have said yes, so now it counts.
Leader > Bank B: do it | Both | The money is taken away and added. Nothing got lost in between.

# Two-factor login | (?:two|2|multi)[- ]factor (?:authentication|login)|2fa|mfa|otp(?: verification| login)*|one[- ]time passwords? | You/user, Website/server, Your phone/phone
You > Website: name + password | Something you know | A password can be stolen. So it is not enough here.
Website > Your phone: code 482 913 | Something you have | The website sends a code to your phone. It is only good for a short time.
Your phone > You: 482 913 | Read it | Only who holds the phone can see it.
You > Website: 482 913 | Type it in | You type in the code.
Website > You: welcome | Both fit | A thief would need your password and your phone. Never tell the code to anybody, not even to your bank.

# Digital signature | digital signatures?|electronic signatures?|code signing | Asha/user, Ravi/user
Asha: hash of the text = 8F2C | A fingerprint | Asha calculates a short fingerprint of her text.
Asha: locks 8F2C with the private key | Signed | She locks the fingerprint with her private key. Nobody else has this key. That is the signature.
Asha > Ravi: text + signature | Send both | The text itself may be read by everybody.
Ravi: opens it with the public key: 8F2C | Open it | Everybody knows her public key. What it opens can only have been locked by her.
Ravi: hash of the text = 8F2C | Compare | Ravi calculates the fingerprint, too. It is the same, so nobody has changed the text.

# Ping and traceroute | (?:ping|trace ?route|icmp)(?: and (?:ping|trace ?route))?(?: command)? | You/laptop, Router 1/router, Router 2/router, Server/server
You > Router 1: may travel 1 step | How far is it? | Every packet has a number: how many steps it may still travel. We begin with 1.
Router 1 > You: time is over, I am Router 1 | The first one answers | Router 1 counts down to 0 and throws the packet away. But it tells us, and so we know its name.
You > Router 2: may travel 2 steps | One more | With 2 steps, the packet comes further.
Router 2 > You: time is over, I am Router 2 | The second one | So we see every router on the way.
You > Server: may travel 3 steps | Arrived | With 3 steps it reaches the goal.
Server > You: here I am, 24 ms | The echo | A ping only asks the last one: are you there, and how long does it take?

# Git push and pull | git (?:push|pull|workflow|commit|basics|branch(?:es|ing)?|merge)(?: and (?:push|pull))?|version control(?: system)? | Your folder/folder, Staging/box, Your repository/database, GitHub/cloud
Your folder > Staging: git add | Choose | You have changed some files. With add you choose what belongs together.
Staging > Your repository: git commit | Take a picture | A commit is a picture of all files at this moment, with a note. You can always go back to it.
Your repository > GitHub: git push | Share it | So far, everything was only on your laptop. Push sends your commits to GitHub.
GitHub > Your repository: git fetch | News from others | Your team has worked, too. Fetch brings their commits.
Your repository > Your folder: git merge | Put together | Merge joins both. git pull does both at once: fetch and merge.

# REST API | (?:rest(?:ful)?|web) apis?|how apis?|what is an api(?! gateway| key)|api calls? | App/phone, API/plug, Database/database
App > API: GET /books/7 | A clear question | An API is like a waiter: you order from a menu, and do not go into the kitchen.
API > Database: look for book 7 | In the kitchen | The API asks the database. The app never sees how that works.
Database > API: the row | Found | The database gives back what it has.
API > App: 200, {"title": "Emma"} | Served | The app gets the answer as JSON, a simple text that every language can read.
App > API: POST /books + a new one | More orders | POST adds something, PUT changes it, and DELETE removes it.
API > App: 201, created | Done | So one server can work with apps, websites and other servers.
"""

# In a circle or a row of places. A thing travels from one to the next
_WAYS = r"""
# Process states | process (?:states?|life ?cycle|state (?:diagram|transitions?))|(?:5|five) state process model | New/seed, Ready/user, Running/chip, Waiting/clock, Finished/flag
New > Ready: admitted | A program starts | The system makes a new process, and puts it into the line.
Ready > Running: gets the processor | Its turn | The scheduler picks it. Now it is really working.
Running > Ready: time is over | Interrupted | Its time is over, so another one may work. It goes back into the line.
Ready > Running: gets the processor | Once more | Soon it has its turn again.
Running > Waiting: needs the disk | It has to wait | It wants to read a file. That takes long, so it gives the processor to others.
Waiting > Ready: data is there | Data is there | The file has been read. But it has to stand in line again.
Ready > Running: gets the processor | Again | It goes on where it had stopped.
Running > Finished: exit | Done | The process has ended, and the system frees its memory.

# Thread life cycle | (?:java )?threads? (?:life ?cycle|states?)(?: in java)?|life ?cycle of (?:a )?threads?(?: in java)? | New/seed, Runnable/user, Running/chip, Blocked/lock, Terminated/flag
New > Runnable: start() | start() | A thread is only an object at first. With start() it becomes ready to run.
Runnable > Running: the scheduler picks it | run() | When the scheduler picks it, its run method is executed.
Running > Blocked: sleep(), wait() or a lock | It waits | It sleeps, waits for another one, or for a lock that somebody else holds.
Blocked > Runnable: notify(), or time is over | Woken up | It may go on, but has to wait for its turn again.
Runnable > Running: the scheduler picks it | Working again | It goes on where it had stopped.
Running > Terminated: run() ends | The end | A thread that has ended cannot be started again.

# Fetch, decode, execute | (?:fetch[- ,]*decode[- ,]*(?:and )?execute|instruction|machine)(?: cycle)|how (?:a |the )?(?:cpu|processor)s?|cpu (?:cycle|works?) | Memory/memory, Fetch/hand, Decode/brain, Execute/gear, Store/disk
Memory > Fetch: the next instruction | Fetch | The processor gets the next instruction from memory. A counter knows where it is.
Fetch > Decode: 0101 … | Decode | The control unit finds out what these bits mean, for example: add two numbers.
Decode > Execute: add 5 and 3 | Execute | The arithmetic unit does it: 5 + 3 = 8.
Execute > Store: 8 | Store | The result goes into a register, or back into memory.
Store > Memory: counter + 1 | And again | The counter moves on. A modern processor does this billions of times every second.

# States of matter | states? of (?:matter|water)|solid,? liquid,? (?:and )?gas|matter states? | Solid/snow, Liquid/water, Gas/wind
Solid > Liquid: melting | It melts | In ice, the molecules hold each other tight. With heat they swing until they get loose.
Liquid > Gas: boiling | It boils | In water they slide past each other. With more heat they fly away one by one.
Gas > Liquid: condensing | It condenses | If it gets colder, they come together again. You see it on a cold window.
Liquid > Solid: freezing | It freezes | Without heat, they take their fixed places again.
Solid > Gas: sublimation | Straight up | Some things skip the liquid part. Dry ice turns into gas at once.

# Water cycle | (?:the )?water cycle|hydrologic(?:al)? cycle|how (?:does )?rains?(?: forms?| works?)? | Sea/water, Cloud/cloud, Mountains/mountain, River/ship
Sea > Cloud: evaporation | The sun warms the sea | Water gets warm and turns into vapour, which nobody can see. It rises.
Cloud > Mountains: rain and snow | It gets cold up there | High up it is cold. The vapour becomes drops, and when they are too heavy, it rains.
Mountains > River: down the hill | It runs down | The water runs down, on the ground and below it, and feeds the plants on its way.
River > Sea: back again | Home again | Rivers bring it back to the sea. It is always the same water, the dinosaurs drank it, too.

# Carbon cycle | (?:the )?carbon cycle | Air/wind, Plants/leaf, Animals/fish, Ground/mountain
Air > Plants: photosynthesis | Plants take it in | Plants take carbon dioxide from the air, and build sugar and wood out of it.
Plants > Animals: food | It is eaten | Animals eat plants, and the carbon becomes a part of them.
Animals > Air: breathing | Breathed out | With every breath, a part goes back into the air.
Animals > Ground: death | Into the ground | What is left sinks into the ground. In millions of years, it becomes coal and oil.
Ground > Air: burning | Burned | We burn in 200 years what took millions of years. So there is more and more of it in the air.

# Nitrogen cycle | (?:the )?nitrogen (?:cycle|fixation) | Air/wind, Soil/seed, Plants/leaf, Animals/cat
Air > Soil: fixation by bacteria | Out of the air | 78 % of the air is nitrogen, but plants cannot use it like that. Bacteria turn it into something useful.
Soil > Plants: nitrates | Into the plants | The roots take it in with the water. Plants build proteins out of it.
Plants > Animals: food | It is eaten | Animals get their nitrogen from plants, or from other animals.
Animals > Soil: waste and death | Back to the soil | Dung and dead animals bring it back. Bacteria take them apart.
Soil > Air: denitrification | Back to the air | Other bacteria let it go into the air again. The circle is closed.

# Rock cycle | (?:the )?rock cycle|igneous,? sedimentary,? (?:and )?metamorphic | Magma/fire, Igneous/mountain, Sediment/box, Metamorphic/molecule
Magma > Igneous: cools down | Hot stone gets hard | Deep down, stone is liquid. When it cools down, it becomes igneous rock, such as granite.
Igneous > Sediment: wind and water | Ground to sand | Wind, ice and water break it into sand. Layer upon layer, it becomes sedimentary rock, such as sandstone.
Sediment > Metamorphic: heat and pressure | Pressed | Deep below, heat and pressure change it into metamorphic rock, such as marble.
Metamorphic > Magma: melts | It melts | Even deeper, it melts. One round takes many millions of years.

# Butterfly life cycle | (?:life ?cycle of (?:a |the )?)?butterfl(?:y|ies)(?: life ?cycle| metamorphosis)?|metamorphosis | Egg/seed, Caterpillar/leaf, Pupa/bag, Butterfly/flower
Egg > Caterpillar: hatches | A tiny egg | A butterfly lays its eggs on a leaf that the young ones like to eat.
Caterpillar > Pupa: eats and grows | Eating | The caterpillar only eats. It grows so fast that its skin bursts several times.
Pupa > Butterfly: changes completely | The great change | Inside the pupa, its body is taken apart and built anew.
Butterfly > Egg: lays eggs | It flies | The butterfly comes out, dries its wings, and looks for a partner. Then it begins again.

# Cell division (mitosis) | (?:mitosis|cell division|cell cycle)(?: phases| stages| process)*|prophase|metaphase | Interphase/cell, Prophase/dna, Metaphase/list, Anaphase/scale, Two cells/group
Interphase > Prophase: DNA was copied | Getting ready | Most of the time, a cell grows. Before it divides, it copies all of its DNA.
Prophase > Metaphase: threads get thick | Packed | The long DNA is packed into thick chromosomes. The wall around the nucleus disappears.
Metaphase > Anaphase: lined up in the middle | In one line | All chromosomes line up in the middle of the cell.
Anaphase > Two cells: pulled apart | Pulled apart | Fine threads pull one copy to each side.
Two cells > Interphase: both grow | Two of them | Two nuclei form, and the cell is pinched off in the middle. Both cells have the same plan.

# Blood circulation | (?:blood )?circulat(?:ion|ory system)(?: of blood)?|(?:human )?heart(?: works?| pumps?| beats?| anatomy| structure)*|how (?:does )?(?:the |our )?(?:human )?heart|double circulation | Right heart/heart, Lungs/wind, Left heart/heart, Body/user
Right heart > Lungs: dark blood | To the lungs | The right half of the heart pumps used blood to the lungs.
Lungs > Left heart: fresh oxygen | It gets fresh air | In the lungs, the blood gives away carbon dioxide and takes in oxygen. Now it is bright red.
Left heart > Body: strong push | Into the whole body | The left half is the strongest muscle. It pushes the blood into every corner, down to the toes.
Body > Right heart: back again | And back | The body uses the oxygen. The veins bring the blood back, about once every minute.

# Digestion | (?:human )?digest(?:ion|ive system)(?: works?| process)*|how (?:do we |food is |does the body )?digest\w*(?: food)? | Mouth/user, Stomach/bag, Small intestine/list, Blood/blood, Large intestine/box
Mouth > Stomach: chewed food | Chew it | Teeth make the food small, and saliva begins to break down starch.
Stomach > Small intestine: a thin soup | An acid bath | Strong acid kills germs, and proteins are cut into pieces. This takes some hours.
Small intestine > Blood: sugar, fats, proteins | The important part | The small intestine is about 6 m long. Here everything useful goes into the blood.
Small intestine > Large intestine: the rest | What is left | The large intestine takes the water out of the rest. Billions of bacteria help.

# Photosynthesis | photosynth\w*(?: process| in plants)*|how (?:do |does )?(?:a )?plants? (?:make|get|eat)s?(?: their)? food | Sun/sun, Leaf/leaf, Air/wind, Roots/tree, Plant/flower
Sun > Leaf: light | Light is the energy | The green in the leaf, chlorophyll, catches the light of the sun.
Roots > Leaf: water | Water from below | The roots send water up through fine tubes.
Air > Leaf: carbon dioxide | Gas from the air | Through tiny holes, the leaf takes in carbon dioxide.
Leaf > Air: oxygen | Oxygen is left | With the energy of the light, water is split. Oxygen is left over, and that is what we breathe.
Leaf > Plant: sugar | Sugar | From the rest, sugar is made: 6 CO₂ + 6 H₂O → C₆H₁₂O₆ + 6 O₂. The plant grows from it.

# Software life cycle | (?:sdlc|software (?:development )?(?:life ?cycle|process))(?: phases| models?| stages)*|(?:waterfall|agile|scrum)(?: model| methodology| process| framework)*|agile (?:vs|and) waterfall | Plan/list, Design/book, Build/code, Test/check, Release/rocket
Plan > Design: what is needed | Listen first | What shall it do, and for whom? Mistakes here are the most expensive ones.
Design > Build: how it fits together | Draw it | Which parts are there, and how do they talk to each other?
Build > Test: the code | Write it | Now it is programmed, best in small pieces.
Test > Release: it works | Try to break it | Tests look for mistakes before users find them.
Release > Plan: what users say | Out it goes | Users tell what is missing. In agile teams one round takes two weeks, with the waterfall it is only one long round.

# Android activity life cycle | (?:android )?activity life ?cycle(?: in android)?|life ?cycle of (?:an? )?(?:android )?activit(?:y|ies) | Created/seed, Started/eye, Resumed/hand, Paused/clock, Stopped/moon, Destroyed/cross
Created > Started: onStart() | onCreate(), then onStart() | The screen is built in onCreate. Then it can be seen.
Started > Resumed: onResume() | You can touch it | Now it is in front, and reacts to your finger.
Resumed > Paused: onPause() | Something in front | A dialog covers a part of it. It can still be seen, but not used.
Paused > Stopped: onStop() | Gone from view | You open another app. This one cannot be seen any more.
Stopped > Started: onRestart(), onStart() | You come back | It is still in memory, and only has to be shown again.
Stopped > Destroyed: onDestroy() | The end | You close it, or the system needs the memory. Save your data before this.

# Machine learning steps | (?:machine learning|ml|data science) (?:pipeline|workflow|process|life ?cycle|steps)|training (?:a |an )?(?:ml |machine learning |ai )?model|how (?:is |does )?(?:ai|machine learning)(?: is)?(?: trained| works?| learns?)* | Data/database, Clean/check, Train/brain, Test/scale, Use/rocket
Data > Clean: raw examples | Collect | Everything begins with examples, such as thousands of photos with names.
Clean > Train: good examples | Clean up | Mistakes, gaps and doubles are removed. This is most of the work.
Train > Test: a model | Learn | The model guesses, sees its mistake, and changes a little. This happens millions of times.
Test > Train: not good enough | Honest check | It is tested with examples that it has never seen. If it fails, it has to learn more.
Test > Use: good enough | Into real life | Now it can be used. When the world changes, new data is needed, and it starts again.

# Four-stroke engine | (?:four|4)[- ]stroke(?: engine| cycle| petrol engine)*|(?:petrol|diesel|car|combustion|ic) engine(?: works?)*|internal combustion(?: engine)?|otto cycle | Intake/wind, Compression/box, Power/fire, Exhaust/cloud
Intake > Compression: air and fuel | 1. Suck | The piston goes down and sucks in air and fuel.
Compression > Power: pressed together | 2. Squeeze | It goes up and presses the mixture together, to about a tenth of its room.
Power > Exhaust: explosion | 3. Bang | A spark lights it. The hot gas pushes the piston down. Only this stroke gives power.
Exhaust > Intake: burnt gas goes out | 4. Blow | The piston goes up and pushes the burnt gas out. Then everything starts again, up to 50 times a second.

# Refrigerator | (?:refrigerat(?:or|ion)|fridge|air ?condition(?:er|ing)|heat pump)(?: cycle| works?| working)* | Compressor/gear, Hot coil/fire, Valve/tool, Cold coil/snow
Compressor > Hot coil: hot gas, high pressure | Press it | The compressor presses a gas together. It gets hot, like a bicycle pump.
Hot coil > Valve: warm liquid | Lose the heat | At the back of the fridge, it gives its heat to the room and becomes liquid. That is why it is warm there.
Valve > Cold coil: very cold | Let it out | Through a tiny hole, the pressure drops suddenly. It gets ice cold.
Cold coil > Compressor: gas again | Take the heat | Inside, it takes the heat from your food and turns into gas. Cold is not made, heat is carried out.

# Traffic light | traffic lights?(?: system| controller| states?)*|finite state machines?|state machines?|fsm|finite automat(?:a|on) | Red/bad, Green/leaf, Yellow/sun
Red > Green: 30 seconds are over | Always one state | A state machine is always in exactly one state. Now it is red.
Green > Yellow: 25 seconds are over | Something happens | An event, here the clock, brings it into the next state.
Yellow > Red: 4 seconds are over | Only allowed ways | From yellow it can only go to red, and never back to green. The arrows say what is possible.
Red > Green: again | Simple and safe | Lifts, ticket machines and games are programmed like this, because nothing unexpected can happen.
"""


# One above the other, from the top. A line is name/picture, a number or a few words, and a sentence or two
_LAYERS = r"""
# OSI model | (?:layers? (?:of|in) (?:the )?)?osi(?: model| layers?| reference model)*|(?:7|seven) layers of (?:the )?(?:osi|network\w*) | bottom
Application/browser | 7: web, mail | This is what programs use, such as the browser. HTTP and DNS belong here.
Presentation/palette | 6: form | It puts data into a form that both sides understand, packs it smaller, and locks it.
Session/clock | 5: talk | It opens a talk between two programs, keeps it going, and closes it.
Transport/truck | 4: TCP, UDP | It cuts data into pieces, counts them, and makes sure that everything arrives. Ports belong here.
Network/router | 3: IP | It finds the way through many networks. Routers work here, with IP addresses.
Data link/network | 2: frames, MAC | It brings data to the next device, and notices mistakes. Switches work here, with MAC addresses.
Physical/plug | 1: bits | Bits become light, electricity or radio waves. Here are the cables and plugs.

# TCP/IP model | (?:layers? (?:of|in) (?:the )?)?tcp[/ -]ip(?: model| layers?| stack| protocol suite)*(?! handshake) | top
Application/browser | HTTP, DNS, SMTP | Programs talk to each other here. It does the work of the three upper layers of the OSI model.
Transport/truck | TCP, UDP | TCP counts every piece and sends lost ones again. UDP is faster, but does not care.
Internet/router | IP | Every packet gets the address where it has to go, and routers pass it on.
Network access/plug | Ethernet, Wi-Fi | It puts the bits on the cable or into the air, and brings them to the next device.

# Layers of the atmosphere | (?:layers? of (?:the )?)?(?:earth'?s )?(?:atmosphere|atmospheric)(?: layers?| structure)* | bottom
Exosphere/satellite | above 700 km | The air ends here, very slowly. Many satellites fly at this height.
Thermosphere/rocket | 85 to 700 km | The space station flies here, and the northern lights shine. The few particles are more than 1,000 °C hot.
Mesosphere/star | 50 to 85 km | Most shooting stars burn up here. It is the coldest layer, down to −90 °C.
Stratosphere/shield | 12 to 50 km | The ozone in it holds back the dangerous rays of the sun. Jets fly at its lower edge.
Troposphere/cloud | 0 to 12 km | We live here. Nearly all clouds and all the weather are in this layer.

# Layers of the earth | (?:layers? of (?:the )?earth|(?:earth'?s |inner |internal )(?:layers|structure)(?: of (?:the )?earth)?|structure of (?:the )?earth) | top
Crust/mountain | 5 to 70 km thick | We live on this thin, hard skin. Below the sea it is thin, and below mountains it is thick.
Upper mantle/fire | to 660 km | The rock is so hot that it moves very slowly, and carries the plates of the crust with it.
Lower mantle/fire | to 2,900 km | It is hotter still, but the pressure keeps the rock solid.
Outer core/water | to 5,150 km | Liquid iron and nickel. Its currents make the magnetic field that protects us.
Inner core/magnet | to 6,371 km | A solid ball of iron, about as hot as the surface of the sun. The pressure keeps it solid.

# Maslow's hierarchy of needs | maslow'?s?(?: hierarchy(?: of needs)?| pyramid| theory)*|hierarchy of needs | bottom
Self-actualization/star | becoming who you are | To use your own talents, learn, and do what gives your life a sense.
Esteem/trophy | respect | To be good at something, to be respected, and to respect yourself.
Love and belonging/heart | friends, family | To be loved, and to belong to a group.
Safety/shield | home, health, money | To live without fear, with a roof over your head and enough money for tomorrow.
Body/food | food, water, sleep | Without these nothing else counts. So the pyramid begins at the bottom.

# Layers of the skin | (?:layers? of (?:the )?(?:human )?skin|(?:human )?skin (?:layers?|structure|anatomy)|structure of (?:the )?(?:human )?skin) | top
Epidermis/shield | as thin as paper | The outer wall. Its dead cells keep water in and germs out. New ones always grow from below.
Dermis/heart | 1 to 4 mm | Here are blood vessels, nerves, sweat glands and the roots of the hairs.
Hypodermis/bag | mostly fat | It keeps you warm, stores energy, and protects you when you fall.

# Memory hierarchy | memory hierarchy|types of (?:computer )?memory|registers?,? cache,? (?:and )?(?:ram|memory) | top
Registers/chip | under 1 ns, some bytes | Inside the processor. It calculates only with what is here.
Cache/lightning | 1 to 20 ns, some MB | Small and very fast. It keeps what was used just now.
Main memory/memory | about 80 ns, some GB | Open programs and their data are here. Without power, everything is gone.
SSD/disk | about 100,000 ns, up to TB | Files stay here, also without power. It is about a thousand times slower than memory.
Hard disk/disk | about 10,000,000 ns, many TB | An arm has to move over a turning disc. It is slow, but cheap for large amounts.
"""


def _steps(lines: list[str]) -> list[tuple[str, str, str, str, str, bool]]:
    found = []
    for line in lines:
        what, title, say = (p.strip() for p in line.split(" | "))
        send = re.fullmatch(r"(.+?) >(x?) (.+?): (.+)", what)
        if send:
            found.append((send[1], send[3], send[4], title, say, bool(send[2])))
        else:
            who, words = what.split(": ", 1)
            found.append((who, "", words, title, say, False))
    return found


def _read(text: str) -> list[tuple[str, str, list[tuple[str, str]], list]]:
    scripts = []
    for part in re.split(r"^# ", text, flags=re.MULTILINE)[1:]:
        head, *lines = [line for line in part.strip().splitlines() if line.strip()]
        name, said, who = re.split(r" \| ", head)
        scripts.append((name.strip(), said.strip(), [tuple(w.strip().rsplit("/", 1)) for w in who.split(", ")], _steps(lines)))
    return scripts


def talk(b: Board, who: list[tuple[str, str]], steps: list[tuple[str, str, str, str, str, bool]]) -> None:
    """Draw messages between lanes, one below the other."""
    lanes = Lanes(b, who, down=min(42, 340 / len(steps)))
    for a, c, words, title, say, lost in steps:
        if c:
            lanes.send(a, c, words, lost=lost)
            b.look(f"i:{a}", f"i:{c}")
        else:
            lanes.note(a, words)
            b.look(f"i:{a}")
        b.step(title, say)


def _rim(x: float, y: float, sx: float, sy: float) -> tuple[float, float]:
    """Return where a line that leaves the middle of a place reaches its edge."""
    reach = min(66 / abs(sx) if sx else 9e9, (44 if sy > 0 else 38) / abs(sy) if sy else 9e9)
    return x + sx * reach, y + sy * reach


def way(b: Board, places: list[tuple[str, str]], steps: list[tuple[str, str, str, str, str, bool]]) -> None:
    """Draw places in a circle. With each step, something goes from one to another."""
    n = len(places)
    cx, cy, rx, ry = WIDTH / 2, 172, 262, 116
    at = {name: (cx + rx * math.cos(2 * math.pi * i / n - math.pi / 2), cy + ry * math.sin(2 * math.pi * i / n - math.pi / 2)) for i, (name, _) in enumerate(places)}
    for name, picture in places:
        x, y = at[name]
        tone = {"bad": "bad"}.get(picture, "")
        b.box(f"b:{name}", x - 62, y - 34, 124, 74, "", tone, round=12)
        b.icon(f"i:{name}", x, y - 8, "star" if picture == "bad" else picture, 36)
        b.text(f"t:{name}", x, y + 32, name, size=13, bold=True)
    ways: list[tuple[str, str]] = []
    for idx, (a, c, words, title, say, _) in enumerate(steps):
        (x, y), (x2, y2) = at[a], at[c]
        long = math.hypot(x2 - x, y2 - y)
        ux, uy = (x2 - x) / long, (y2 - y) / long
        aside = 11 if (c, a) in ways or any(s[:2] == (c, a) for s in steps) else 0
        dx, dy = -uy * aside, ux * aside

        start, end = _rim(x + dx, y + dy, ux, uy), _rim(x2 + dx, y2 + dy, -ux, -uy)
        for old in range(idx):
            b.tone("soft", f"a{old}")
        b.line(f"a{idx}", *start, *end, tone="active", arrow=True)
        ways.append((a, c))
        b.look(f"b:{a}", tone="soft")
        b.look(f"b:{c}")
        b.look(f"i:{c}", tone="onactive")
        b.look(f"t:{c}", tone="onactive")
        said = wrap(words, 190, 15, 2)
        b.box("w", cx - 100, cy - 22, 200, 44, said, "words", size=15, once=True) if n > 2 and not _crosses(start, end, cx, cy) else b.text("w", cx, cy + ry + 60, words, "accent", 15, once=True)
        b.mover("go", [start, end], 1.4)
        b.step(title, say)


def _crosses(start: tuple[float, float], end: tuple[float, float], cx: float, cy: float) -> bool:
    """Tell whether an arrow goes through the middle, where the words stand."""
    return any(abs(start[0] + (end[0] - start[0]) * t / 20 - cx) < 104 and abs(start[1] + (end[1] - start[1]) * t / 20 - cy) < 26 for t in range(21))


def draw_layers(b: Board, data: dict[str, Any]) -> None:
    """Draw things that lie one above the other, and light them up one by one."""
    layers = data["steps"]
    h = min(54, 330 / len(layers))
    for i, layer in enumerate(layers):
        y = 16 + i * (h + 5)
        b.box(f"b{i}", 150, y, 400, h, layer["title"], deep=True, size=15)
        b.icon(f"i{i}", 178, y + h / 2, layer["picture"], min(28, h - 8))
        if layer["note"]:
            b.text(f"n{i}", 570, y + h / 2 + 5, layer["note"], "soft", 13, "left")
    order = range(len(layers) - 1, -1, -1) if data["up"] else range(len(layers))
    for i in order:
        b.look(f"b{i}")
        b.look(f"i{i}", tone="onactive")
        b.step(layers[i]["title"], layers[i]["say"])
        b.tone("soft", f"b{i}")


def _register(text: str, draw: Callable) -> None:
    for name, said, who, steps in _read(text):
        def show(b: Board, ask: Ask, who: list = who, steps: list = steps) -> None:
            draw(b, who, steps)

        METHODS.append(Method(name, re.compile(rf"\b(?:{said})\b", re.IGNORECASE), show, ""))


def _register_layers(text: str) -> None:
    for part in re.split(r"^# ", text, flags=re.MULTILINE)[1:]:
        head, *lines = [line for line in part.strip().splitlines() if line.strip()]
        name, said, begin = re.split(r" \| ", head)
        layers = []
        for line in lines:
            title, note, say = line.split(" | ")
            title, picture = title.rsplit("/", 1)
            layers.append({"title": title, "picture": picture, "note": note, "say": say})

        def show(b: Board, ask: Ask, data: dict = {"steps": layers, "up": begin.strip() == "bottom"}) -> None:  # noqa: B006 - it is only read
            draw_layers(b, data)

        METHODS.append(Method(name.strip(), re.compile(rf"\b(?:{said.strip()})\b", re.IGNORECASE), show, ""))


_register(_TALKS, talk)
_register(_WAYS, way)
_register_layers(_LAYERS)
