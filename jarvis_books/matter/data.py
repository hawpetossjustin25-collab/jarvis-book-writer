"""Fixed facts for The Matter Compiler: the starting world, the industries, research stages, evidence levels and
leaderboard categories. Starting populations and economies are rounded 2024 estimates, used only as the game's
opening; from distribution day on, the world's own simulation moves every number."""
from __future__ import annotations

REAL_SECONDS_PER_DAY = 40  # forty seconds of real time is one simulated day, online or offline
WORK_DAYS_PER_DAY = 2  # people get two days of work done in every calendar day; births, deaths and aging follow
# the calendar, so nobody ages twice as fast
POPULATION_X = 3  # the game world holds three times the opening estimates below, with the same income per person

# name: (population, GDP in US$ a year, births and deaths per 1,000 people a year, labour force share,
#        unemployment, government share, investment share, trade openness)
REGIONS: dict[str, tuple] = {
    "United States": (340_000_000, 29.0e12, 11.0, 9.5, 0.50, 0.041, 0.36, 0.21, 0.13),
    "China": (1_410_000_000, 18.7e12, 6.4, 7.9, 0.55, 0.051, 0.27, 0.42, 0.19),
    "India": (1_440_000_000, 3.9e12, 16.0, 7.4, 0.42, 0.078, 0.28, 0.31, 0.22),
    "European Union": (450_000_000, 19.4e12, 8.2, 11.4, 0.49, 0.060, 0.47, 0.22, 0.30),
    "Japan": (124_000_000, 4.0e12, 6.0, 12.9, 0.55, 0.025, 0.38, 0.26, 0.20),
    "Brazil": (212_000_000, 2.2e12, 12.0, 7.0, 0.51, 0.070, 0.38, 0.17, 0.16),
    "Russia": (144_000_000, 2.2e12, 8.5, 13.0, 0.52, 0.025, 0.36, 0.21, 0.23),
    "Indonesia": (281_000_000, 1.4e12, 15.0, 7.0, 0.50, 0.050, 0.17, 0.29, 0.21),
    "Nigeria": (229_000_000, 0.25e12, 35.0, 12.0, 0.36, 0.050, 0.10, 0.15, 0.17),
    "Pakistan": (245_000_000, 0.37e12, 26.0, 6.5, 0.32, 0.070, 0.17, 0.13, 0.14),
    "Mexico": (130_000_000, 1.85e12, 14.0, 7.0, 0.47, 0.027, 0.24, 0.23, 0.38),
    "Rest of Africa": (1_270_000_000, 2.6e12, 32.0, 8.0, 0.40, 0.090, 0.20, 0.20, 0.25),
    "Rest of Asia and Oceania": (1_200_000_000, 11.0e12, 15.0, 7.0, 0.48, 0.045, 0.27, 0.27, 0.35),
    "Rest of the Americas": (360_000_000, 3.9e12, 12.0, 7.5, 0.49, 0.065, 0.36, 0.20, 0.24),
    "Rest of Europe": (280_000_000, 6.5e12, 10.0, 10.0, 0.48, 0.055, 0.40, 0.21, 0.28),
}
REGION_ORDER = tuple(REGIONS)

# industry: (share of every economy's output, how much a Matter Compiler can change how it is made)
SECTORS: dict[str, tuple[float, float]] = {
    "services": (0.620, 0.05),
    "construction": (0.060, 0.90),
    "infrastructure": (0.030, 0.80),
    "vehicles": (0.030, 1.00),
    "ships": (0.005, 0.80),
    "machines": (0.030, 1.00),
    "robotics": (0.005, 1.00),
    "electronics": (0.020, 0.90),
    "computing": (0.015, 0.80),
    "communications": (0.020, 0.60),
    "software and AI": (0.030, 0.20),
    "consumer goods": (0.060, 1.00),
    "pharma and biotech": (0.020, 0.50),
    "agriculture and food": (0.055, 0.40),
}
SECTOR_ORDER = tuple(SECTORS)
GOODS = tuple(s for s in SECTOR_ORDER if s != "services")

COMPILER_BOOST = 0.5  # a goods industry with every worker holding a compiler makes half as much again at first
MONEY_GROWTH = 0.035  # yearly; prices follow money growth less real growth
LABOUR_SHARE = 0.55
TAX_SHARE = 0.30
CAPITAL_RETURN = 0.10  # yearly growth from each dollar of investment share
FRONTIER_INCOME = 150_000.0  # output a person a year a region's own capital can reach before compiler gains;
# growth slows as a region nears it (and capacity follows its workforce), so centuries of play stay finite
PRICE_ANCHOR_YEARS = 10.0  # central banks pull each price index back toward 1.0 over about this long
TECH_CAP = 10.0  # no industry's technology can pass ten times today's, whatever the formulas do
MAX_DAILY_GROWTH = 0.01  # no economy may grow more than 1% in one day: anything more is a broken formula
# people: with a game day every 40 s the world lives centuries, so birth rates settle the way real ones do
CARRYING_X = 2.5  # a region can hold this many times its starting population (more with better construction)
CARRYING_TECH_EXP = 0.2  # construction technology's pull on that (10x technology -> about 1.6x more room)
FERTILITY_YEARS = 25.0  # years for a birth rate to close most of the gap to where it is heading
CROWDING_PULL = 0.3  # how far below replacement births fall when a region holds more people than it has room for
# history kept in matter.db: a real day is 2,160 game days, so old detail is thinned while the world goes on
KEEP_HISTORY_DAYS = 3650  # everyday events, retired inventions and finished research: the last ten game years
KEEP_MAJOR_DAYS = 36525  # major events: the last hundred game years
KEEP_BOARD = 100  # every leaderboard category keeps at least its best 100 entries forever
PRUNE_EVERY = 365  # game days between thinning passes

# research moves through these evidence stages in order (the test suite's categories)
STAGES = ("hypothesis", "published evidence", "computational prediction", "laboratory validation",
          "preclinical evidence", "clinical evaluation", "approved application")
STAGE_PASS = (0.75, 0.65, 0.55, 0.45, 0.50, 0.60)  # chance each stage leads to the next
RESEARCH_FIELDS = {
    "medicine": ("a heart disease", "a rare genetic disorder", "a common cancer", "a lung disease",
                 "an infection that resists drugs", "a brain disease", "diabetes", "a liver disease",
                 "an eye disease", "a blood disorder"),
    "biotechnology": ("crop yields", "enzymes for recycling", "lab-grown tissue", "faster vaccine production",
                      "clean bio-fuels"),
    "pharmaceutical manufacturing": ("continuous drug production", "cheaper antibiotics", "stable insulin",
                                     "small-batch rare medicines"),
    "materials": ("stronger concrete", "lighter steel", "self-repairing coatings", "room-temperature magnets"),
    "energy": ("cheaper solar cells", "longer-lasting batteries", "safer reactors", "grid storage"),
}

# Real-World Acceleration evidence: the game can only reach "simulated"; the rest need real people and real tests
EVIDENCE = ("theoretical", "simulated", "prototype-tested", "independently validated")
GAME_EVIDENCE = ("theoretical", "simulated")

LEADERBOARD = ("technologies", "products", "businesses", "machines", "inventions", "artificial intelligence",
               "software", "electronics and computing", "phones and communications", "other creations")
CATEGORY_SECTOR = {
    "technologies": "machines", "products": "consumer goods", "businesses": "services",
    "machines": "machines", "inventions": "robotics", "artificial intelligence": "software and AI",
    "software": "software and AI", "electronics and computing": "computing",
    "phones and communications": "communications", "other creations": "consumer goods",
}

# Manufacturing Knowledge Memory: every process an industry can improve; each improvement has generations
PROCESSES = ("material selection", "part design", "assembly", "joining", "finishing", "quality inspection",
             "energy use", "waste recovery")
IMPROVEMENT_STEPS = ("research", "reverse engineering", "design", "simulation", "validation", "incorporation")

# the player's company on distribution day
COMPANY_CASH = 40e9
COMPANY_CREDIT = 20e9  # it may borrow this much; past it, shipping free compilers pauses
COMPILER_UNIT_COST = 60.0
LINE_CAPACITY = 20_000  # compilers a production line ships a day
START_LINES = {"United States": 30, "China": 30, "India": 20, "European Union": 20}
LINE_COST = 250e6
FEEDSTOCK_SHARE = 0.015  # the company sells feedstock for 1.5% of what compilers make
RD_BUDGET = 20e6  # a day
MAX_NOTABLE_BUSINESSES = 300
MAX_ACTIVE_INVENTIONS = 400
MAX_ACTIVE_RESEARCH = 150

NAME_PARTS = (
    ("Lumen", "Ferro", "Helix", "Nova", "Quanta", "Atlas", "Cobalt", "Vela", "Orbit", "Strata", "Kestrel", "Prism",
     "Tidal", "Ember", "Aurora", "Granite", "Zephyr", "Vertex", "Solace", "Meridian"),
    ("Works", "Labs", "Forge", "Systems", "Dynamics", "Foundry", "Cooperative", "Industries", "Makers", "Studio"),
)
THING = {
    "technologies": ("Fabric", "Lattice", "Process", "Method", "Core"),
    "products": ("Kit", "Home Set", "Tool", "Appliance", "Pack"),
    "businesses": ("Service", "Exchange", "Network", "Market", "Co-op"),
    "machines": ("Press", "Mill", "Loader", "Printer Frame", "Drill"),
    "inventions": ("Assembler", "Arm", "Crawler", "Drone", "Sorter"),
    "artificial intelligence": ("Mind", "Planner", "Tutor", "Copilot", "Model"),
    "software": ("OS", "Suite", "Engine", "Toolkit", "Studio"),
    "electronics and computing": ("Chip", "Board", "Server", "Laptop", "Sensor"),
    "phones and communications": ("Phone", "Mesh Radio", "Satellite Link", "Earpiece", "Relay"),
    "other creations": ("Sculpture", "Instrument", "Garden", "Toy", "Boat"),
}
LAB_WORDS = ("Institute", "Research Center", "University Lab", "Foundation", "Biotech")

# people: everyone is a permanent number; making something innovative (an invention rated at least
# INNOVATION_RATING) earns that person a permanent name and a place in the Collective, where every named person
# works together on one project at a time
PERSON_DIGITS = 7  # numbers show at least this many digits, like #0042117
INNOVATION_RATING = 60.0
PERSON_SHARE = 0.3  # share of inventions made by one person (the rest come from businesses and labs)
REPEAT_INNOVATOR = 0.25  # chance a person-made invention comes from someone already named
COLLECTIVE_MIN = 3  # named members needed before the Collective takes on a project
COLLECTIVE_WORK_DAYS = (60, 180)  # how long one Collective project takes, whatever the size of the Collective
NAMED_AGE_YEARS = (20, 60)  # how old someone alive on distribution day is when they earn their name
ADULT_YEARS, OLDEST_YEARS = 20, 85  # innovators are picked from the numbers of people born this long ago
OLD_AGE_YEARS = 60.0  # named people's yearly chance of dying: 1% at this age, rising tenfold every
MORTALITY_DECADE = 21.0  # this many years (scaled by the world's health)
GIVEN_NAMES = ("Ada", "Amara", "Anika", "Bao", "Carmen", "Dara", "Elif", "Emeka", "Farah", "Hana", "Ines", "Ivo",
               "Jun", "Kai", "Kofi", "Lena", "Luca", "Maya", "Mateo", "Nadia", "Nia", "Omar", "Priya", "Rafael",
               "Rin", "Sana", "Sofia", "Tariq", "Thandi", "Tomas", "Uma", "Vera", "Wei", "Yara", "Yusuf", "Zane",
               "Zara", "Arjun", "Leila", "Mika")
FAMILY_NAMES = ("Abara", "Adeyemi", "Almeida", "Banerjee", "Castillo", "Chen", "Dahl", "Diallo", "Eriksen", "Fischer",
                "Garcia", "Haddad", "Ito", "Ivanova", "Jensen", "Kaur", "Kim", "Kowalski", "Lindqvist", "Mbeki",
                "Moreau", "Nakamura", "Novak", "Okafor", "Oliveira", "Petrov", "Quispe", "Rahman", "Rossi", "Sato",
                "Silva", "Suleiman", "Tanaka", "Torres", "Usman", "Varga", "Wang", "Weber", "Yilmaz", "Zhou")
