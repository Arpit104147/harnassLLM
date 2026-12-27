"""Topics from many subjects, and which picture shows them well.

A line is a question, then the known method that the app draws by itself, or `~` and the kinds of pictures that
fit. The first test is whether a known method is found, and no wrong one. The second one is whether the words of
the question name a kind that fits. Where they name none, the model is asked, and `-` counts as no answer.

    python -m evals.animation_topics            # how many are right, and which are not
"""

from __future__ import annotations


TOPICS = """
binary search | Binary search
how does bubble sort work with 5 3 8 1 | Bubble sort
quick sort step by step | Quick sort
merge sort vs quick sort | Merge sort, Quick sort
heap sort algorithm | Heap sort
counting sort example | Counting sort
stack push and pop | Stack
queue data structure | Queue
circular queue in c | Circular queue
linked list insertion and deletion | Linked list
reverse a linked list | Reverse a linked list
infix to postfix conversion using stack | Infix to postfix
hashing with linear probing | Hash table
binary search tree insertion 50 30 70 20 40 | Binary search tree
inorder preorder postorder traversal | Tree traversals
avl tree rotations | AVL tree
max heap insertion | Heap
trie data structure | Trie
huffman coding of MISSISSIPPI | Huffman coding
bfs traversal of a graph | Breadth-first search
bfs vs dfs | Breadth-first search, Depth-first search
dijkstra algorithm from A to F | Dijkstra's shortest path
minimum spanning tree | Kruskal's algorithm
prim's algorithm | Prim's algorithm
topological sorting | Topological sort
floyd warshall algorithm | Floyd–Warshall
0/1 knapsack problem | Knapsack problem
longest common subsequence | Longest common subsequence
recursion | Recursion: factorial
fibonacci using recursion | Fibonacci with recursion
tower of hanoi with 3 disks | Tower of Hanoi
n queens problem | N queens
sliding window technique | Sliding window
two pointer technique | Two pointers
kmp algorithm | Knuth–Morris–Pratt (KMP)
fcfs scheduling | First come, first served
round robin scheduling with time quantum 2 | Round robin
sjf vs fcfs | Shortest job first, First come, first served
lru page replacement algorithm | LRU page replacement
paging in operating system | Paging
deadlock in os | Deadlock
banker's algorithm | Banker's algorithm
producer consumer problem | Producer and consumer
process states | Process states
disk scheduling algorithms | FCFS disk scheduling
tcp three way handshake | TCP three-way handshake
how dns works | DNS lookup
how https works | TLS handshake
what happens when a website loads | HTTP request
go back n protocol | Go-Back-N
subnetting 192.168.1.0/26 | Subnetting
crc error detection | CRC
hamming code | Hamming code
tcp congestion control | TCP congestion control
dhcp process | DHCP
oauth login | Sign in with OAuth
jwt authentication | Login with a token (JWT)
rsa algorithm | RSA encryption
diffie hellman key exchange | Diffie–Hellman
blockchain | Blockchain
sql joins | SQL joins
cpu pipelining | Pipelining
cache memory mapping | Cache mapping
fetch decode execute cycle | Fetch, decode, execute
decimal to binary conversion of 25 | Decimal to binary
2's complement | Two's complement
logic gates | Logic gates
full adder | Adder circuits
floating point representation | IEEE 754 floating point
gradient descent | Gradient descent
linear regression | Linear regression
k means clustering | K-means clustering
neural network | Neural network
convolutional neural network | Convolution
attention mechanism in transformers | Attention
decision tree | Decision tree
overfitting | Overfitting
confusion matrix | Confusion matrix
git push and pull | Git push and pull
rest api | REST API
matrix multiplication | Matrix multiplication
quadratic equation | Quadratic equation
pythagoras theorem | Pythagorean theorem
derivative of x^2 | Derivative
integration as area under the curve | Integral
sine wave and unit circle | Sine and the unit circle
fourier series | Fourier series
normal distribution | Normal distribution
gcd of 48 and 18 | Euclid's algorithm (GCD)
sieve of eratosthenes | Sieve of Eratosthenes
long division 952 by 7 | Long division
adding fractions 1/2 and 1/3 | Adding fractions
venn diagram | Sets and Venn diagrams
permutation and combination | Permutations and combinations
probability of two dice | Two dice
mean median mode | Mean, median and mode
compound interest at 8% for 10 years | Compound interest
gaussian elimination | Gaussian elimination
projectile motion | Projectile motion
free fall from 80 m | Free fall
simple pendulum | Pendulum
simple harmonic motion | Spring and simple harmonic motion
doppler effect | Doppler effect
refraction of light | Refraction of light
convex lens ray diagram | Lens and image
ohm's law | Ohm's law
newton's laws of motion | Newton's laws of motion
newton's third law | Newton's laws of motion
conservation of momentum | Collisions and momentum
conservation of energy | Energy conservation
kepler's laws | Orbits and Kepler's laws
capacitor charging | Capacitor charging
boyle's law | Gas laws
amplitude modulation | AM and FM
sampling and quantization | Sampling and quantization
pwm | PWM
four stroke engine | Four-stroke engine
how does a refrigerator work | Refrigerator
structure of atom | Structure of an atom
ionic bond | Ionic bond
ph scale | pH scale
balance the equation H2 + O2 -> H2O | Balancing an equation
radioactive decay | Half-life
states of matter | States of matter
photosynthesis | Photosynthesis
water cycle | Water cycle
nitrogen cycle | Nitrogen cycle
dna replication | DNA replication
protein synthesis | DNA to protein
mitosis | Cell division (mitosis)
how the human heart works | Blood circulation
digestive system | Digestion
punnett square | Punnett square
solar system | Solar system
phases of the moon | Phases of the moon
solar eclipse | Solar and lunar eclipse
rock cycle | Rock cycle
butterfly life cycle | Butterfly life cycle
supply and demand | Supply and demand
break even analysis | Break-even point
how upi payment works | UPI payment
how emails are sent | E-mail
sdlc | Software life cycle
history of the internet | ~ timeline
history of computers | ~ timeline
world war 2 | ~ timeline
indian independence movement | ~ timeline
the french revolution | ~ timeline
life of mahatma gandhi | ~ timeline
the moon landing | ~ timeline
rise and fall of the roman empire | ~ timeline
evolution of mobile phones | ~ timeline
the cold war | ~ timeline
generations of computers | ~ timeline
history of india from 1857 to 1947 | ~ timeline
tcp vs udp | ~ comparison
difference between compiler and interpreter | ~ comparison
ac vs dc current | ~ comparison
plant cell vs animal cell | ~ comparison
python vs java | ~ comparison
difference between mitosis and meiosis | ~ comparison
sql vs nosql | ~ comparison
ram vs rom | ~ comparison
advantages and disadvantages of nuclear energy | ~ comparison
electric car vs petrol car | ~ comparison
capitalism vs socialism | ~ comparison
difference between virus and bacteria | ~ comparison
petrol or diesel car which one is better | ~ comparison
layers of the osi model | OSI model
layers of the earth | Layers of the earth
layers of the atmosphere | Layers of the atmosphere
maslow's hierarchy of needs | Maslow's hierarchy of needs
tcp/ip model layers | TCP/IP model
food pyramid | ~ layers
layers of the skin | Layers of the skin
types of machine learning | ~ tree
classification of living things | ~ tree
types of triangles | ~ tree
types of sql commands | ~ tree
kinds of energy | ~ tree
types of computer networks | ~ tree
classification of elements | ~ tree
how to calculate the area of a circle | ~ calculation
derive the equations of motion | ~ calculation
proof that the square root of 2 is irrational | ~ calculation
how much is 18% tax on 2500 | ~ calculation
convert 30 celsius to fahrenheit | ~ calculation
volume of a cylinder with radius 3 and height 5 | ~ calculation
solve for the speed of a train that needs 3 hours for 240 km | ~ calculation
derive the lens formula | ~ calculation
heartbeat ecg curve | ~ curve
stress strain curve of steel | ~ curve
sleep cycle during the night | ~ curve
business cycle | ~ curve
blood sugar over time after a meal | ~ curve
temperature during the day in a desert | ~ curve
product life cycle | ~ curve
the tallest buildings in the world | ~ bars
speeds of animals | ~ bars
population of the biggest countries | ~ bars
composition of the air | ~ bars parts
the largest deserts | ~ bars
how much water is in our body | ~ bars - parts places
parts of a flower | ~ parts
parts of a computer | ~ parts
causes of world war 1 | ~ parts timeline
features of the indian constitution | ~ parts
effects of global warming | ~ parts
symptoms of diabetes | ~ parts
principles of oop | ~ parts
benefits of yoga | ~ parts
structure of a cell | ~ parts
anatomy of the eye | ~ parts
fundamental rights in india | ~ parts
how a bill becomes a law | ~ flow
supply chain of a phone | ~ flow
how chocolate is made | ~ flow
how steel is made | ~ flow
how a court case works | ~ flow - parts
election process in india | ~ flow
how paper is made | ~ flow
steps to start a company | ~ flow
ci/cd pipeline | ~ flow
recipe for paneer butter masala | ~ flow
how to bake bread | ~ flow
how vaccines are made | ~ flow
how does a virtual machine work | ~ - places flow
virtual memory and swap | ~ - places
how vaccines work | ~ - places flow
how a volcano erupts | ~ - places
how an airplane flies | ~ - places parts
how does wifi work | ~ - places flow
greenhouse effect | ~ - places flow
how muscles grow | ~ - places flow
how a microwave oven works | ~ - places
how do batteries work | ~ - places flow
how the eye sees | ~ - places flow
how do bees make honey | ~ - places flow
how inflation happens | ~ - places flow curve
how does a nuclear reactor work | ~ - places flow
load balancing | ~ - places flow
docker containers | ~ - places parts layers
how garbage collection works in java | ~ - places
how a rocket reaches orbit | ~ - places flow curve
how a tree drinks water | ~ - places flow
why do we have seasons | ~ - places parts
how earthquakes happen | ~ - places
how a gps finds you | ~ - places flow
offside rule in football | ~ - places parts
how does lbw work in cricket | ~ - places parts flow
how to swim freestyle | ~ - flow places parts
how a song is written | ~ - flow parts
passive voice in english grammar | ~ - parts comparison places
the tenses in english | ~ - tree parts
sonnet of shakespeare | ~ - parts timeline
how perspective drawing works | ~ - places flow parts
what is love | ~ - parts places
why is the sky blue | ~ - places
how do i fall asleep faster | ~ - flow parts places
how a credit score works | ~ - parts places flow
stock market | ~ - places flow parts
how insurance works | ~ - places flow
mughal architecture | ~ - parts timeline
gst in india | ~ - flow parts
climate zones of the earth | ~ - parts layers tree
monsoon in india | ~ - places flow
tides | ~ - places
black holes | ~ - parts places
the big bang | ~ - timeline places
photosensitive resistors in a circuit | ~ - places parts
how does a transistor work | ~ - places parts
bridge rectifier | ~ - places flow curve
reinforced concrete | ~ - parts layers
how a suspension bridge holds | ~ - places parts
nested for loop | ~ code
how does a while loop work in c | ~ code
how does insertion sort work on 9 4 6 2 | Insertion sort
animate selection sort please | Selection sort
explain binary search with 2 4 6 8 10 12 find 10 | Binary search
what is a hash map | Hash table
dequeue and enqueue operations | Queue
how do you delete a node in a bst | Delete from a search tree
level order traversal | Tree traversals
a* pathfinding | A* search
bellman ford shortest path | Bellman–Ford
travelling salesman problem | Travelling salesman
edit distance between horse and ros | Edit distance
kadane algorithm | Kadane's algorithm
priority scheduling in operating systems | Priority scheduling
shortest remaining time first | Shortest remaining time first
optimal page replacement | Optimal page replacement
elevator algorithm | SCAN disk scheduling
semaphore | Producer and consumer
dining philosophers | Dining philosophers
first fit best fit worst fit | Memory allocation
stop and wait protocol | Stop-and-wait
arp protocol | ARP
2 phase commit | Two-phase commit
caesar cipher with shift 4 | Caesar cipher
sha 256 hashing | Hash functions
digital signature | Digital signature
xor gate | Logic gates
hexadecimal conversion of 255 | Decimal to binary
binary addition of 1011 and 1101 | Binary addition
knn algorithm | K-nearest neighbours
relu and sigmoid | Activation functions
prime numbers up to 100 | Sieve of Eratosthenes
prime factorization of 90 | Prime factorization
determinant of a 3x3 matrix | Determinant
solve 2x + 5 = 15 | Linear equation
newton raphson method | Newton's method
graph of y = x^3 - 3x | Graph of a function
taylor series of sin x | Taylor series
exponential growth of bacteria | Exponential growth
snell's law | Refraction of light
hooke's law | Spring and simple harmonic motion
kinetic and potential energy | Energy conservation
elastic collision of two balls | Collisions and momentum
block on an inclined plane | Inclined plane
latent heat | Heating water
electron configuration of iron | Structure of an atom
formation of sodium chloride | Ionic bond
carbon dating | Half-life
transcription and translation | DNA to protein
mendel's pea experiment | Punnett square
carbon cycle | Carbon cycle
planets in order | Solar system
lunar eclipse | Solar and lunar eclipse
spread of a virus in a city | Spread of an infection (SIR)
predator and prey | Predator and prey
credit card payment | Card payment
two factor authentication | Two-factor login
cookies and sessions | Cookies and sessions
android activity lifecycle | Android activity life cycle
history of electricity | ~ timeline
timeline of the mughal empire | ~ timeline
world war 1 | ~ timeline
the industrial revolution | ~ timeline
biography of apj abdul kalam | ~ timeline
history of cricket | ~ timeline
the space race | ~ - timeline
how the telephone was invented | ~ timeline flow
harry potter story | ~ - timeline parts
http vs https | ~ comparison
difference between speed and velocity | ~ comparison
stack vs heap memory | ~ comparison
android vs ios | ~ comparison
weather vs climate | ~ comparison
difference between process and thread | ~ comparison
series vs parallel circuits | ~ comparison
acid vs base | ~ comparison
renewable and non renewable energy difference | ~ comparison
veins and arteries difference | ~ comparison
layers of the ocean | ~ layers
levels of organization in biology | ~ layers
software architecture layers | ~ layers
layers of a cake | ~ layers
memory hierarchy | Memory hierarchy
layers of the sun | ~ layers
types of clouds | ~ tree
types of rocks | ~ tree
types of joints in the body | ~ tree
types of operating systems | ~ tree
animal classification | ~ tree -
the periodic table groups | ~ - tree parts
types of angles | ~ tree
area of a triangle with base 6 and height 4 | ~ calculation
derive the quadratic formula | ~ calculation
prove that the angles of a triangle add up to 180 | ~ calculation
emi for a loan of 100000 at 9% for 12 months | ~ calculation - flow bars
density of an object with mass 20 and volume 4 | ~ calculation -
how to find the average speed | ~ calculation - flow
simplify (x+2)(x-3) | ~ calculation
temperature of coffee cooling over time | ~ curve
rainfall over the year in mumbai | ~ curve - bars
learning curve | ~ curve
stock price during a crash | ~ - curve flow places
the longest rivers in the world | ~ bars
calories of fruits | ~ bars
distance of the planets from the sun | Solar system
military spending of countries | ~ - bars
parts of a plant | ~ parts
components of a computer network | ~ parts
reasons for the fall of the soviet union | ~ parts timeline
characteristics of living things | ~ parts
organs of the human body | ~ parts
structure of a neuron | ~ parts
features of python | ~ parts
principles of design | ~ parts
swot analysis of a startup | ~ parts
how cars are made | ~ flow
how a parcel gets delivered | ~ flow -
how cheese is made | ~ flow
how tea is processed | ~ flow -
loan approval process | ~ flow -
how a patent is granted | ~ - flow
steps of the scientific method | ~ flow
how to change a tyre | ~ - flow
hiring process in a company | ~ flow
recipe for pancakes | ~ flow
how voting works | ~ - flow
how does an earthquake happen | ~ - places
how lungs work | ~ - places flow
how do kidneys filter blood | ~ - places flow
how vaccines train the immune system | ~ - places flow
how solar panels work | ~ - places flow
how a wind turbine makes electricity | ~ - places flow
how an electric motor works | ~ - places flow
how does a touch screen work | ~ - places parts
how does bluetooth connect | ~ - places flow
how search engines work | ~ - places flow
how does facial recognition work | ~ - places flow
how does a lock and key work | ~ - places
how do magnets work | ~ - places
how a dam produces electricity | ~ - places flow
how clouds form | ~ - places flow
how do planes land | ~ - places flow
how does noise cancelling work | ~ - places
how memory works in the brain | ~ - places flow
what causes thunder | ~ - places flow parts
how does soap clean | ~ - places
how glue sticks | ~ - places
how does a zip file work | ~ - places
what is democracy | ~ - parts
what is an api gateway | ~ - places flow
kubernetes pods | ~ - places parts
how compound eyes of insects work | ~ - places parts
how a guitar makes sound | ~ - places flow
karma in hinduism | ~ - parts
the monty hall problem | ~ - calculation places
how to tie a tie | ~ - flow
chess opening principles | ~ parts -
the water jug riddle | ~ - flow calculation places
what is quantum computing | ~ - parts places
schrodinger's cat | ~ - places
einstein theory of relativity | ~ - parts places calculation
how black friday sales affect prices | ~ - curve flow
""".strip().splitlines()


def topics() -> list[tuple[str, list[str], list[str]]]:
    """Return each question with the known methods it means, or the kinds of pictures that fit."""
    found = []
    for line in TOPICS:
        question, _, wanted = line.partition(" | ")
        if wanted.startswith("~"):
            found.append((question, [], wanted[1:].split()))
        else:
            # A name may have a comma itself
            names = [wanted] if wanted.startswith("First come") or wanted in _WITH_COMMA else _names(wanted)
            found.append((question, names, []))
    return found


_WITH_COMMA = ("Mean, median and mode", "Fetch, decode, execute")


def _names(text: str) -> list[str]:
    text = text.replace("First come, first served", "First come; first served")
    return [n.replace(";", ",") for n in text.split(", ")]


def main() -> None:
    from harnass.engine.animation_kinds import kind_for
    from harnass.engine.animation_methods import exact, methods_in

    known = right = named = asked = 0
    everything = topics()
    for question, methods, kinds in everything:
        drawn = exact(question)
        found = [m.name for m in methods_in(question)] if drawn else []
        if drawn:
            known += 1
            right += found == methods
            if found != methods:
                print(f"  WRONG METHOD  {question}: {found}, wanted {methods or kinds}")
            continue
        kind = kind_for(question)
        if not kinds:
            print(f"  NOT FOUND     {question}: {kind or '-'}, wanted {methods}")
        elif (kind or "-") in kinds:
            named += bool(kind)
            asked += not kind
        else:
            print(f"  WRONG PICTURE {question}: {kind or '-'}, wanted {kinds}")
    good = right + named + asked
    print(f"{good} of {len(everything)} right: {right} drawn by the app itself, {named} pictures from the words, {asked} times the model is asked")


if __name__ == "__main__":
    import harnass.tools  # noqa: F401

    main()
