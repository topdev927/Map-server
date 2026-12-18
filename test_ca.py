"""California (Caltrans TR-0772) layout: road-list parsing and route-number canonicalisation.
Uses the permit text as pdfplumber extracts it, so no PDFs are needed."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import extract_route as X
import rules_extract as R

HEAD = """STATE OF CALIFORNIA • DEPARTMENT OF TRANSPORTATION PERMIT VALID: PERMIT NUMBER:
TRANSPORTATION PERMIT FROM: 11/0 3/2026
e26-103588
"""
EL = HEAD + """ORIGIN: I-40 @ AZ Line DESTINATION: 10800 San Sevaine Way, Mira Loma, CA 91752
AUTHORIZED HIGHWAYS (City and/or County permits may be required whenever the * is shown in the route.)
* from AZ LINE 40 - 040W - 015S - 060E - to COUNTRY VILLAGE RD exit (MISSION BLVD S/B OFF RAMP) *
S/B 15 TO E/B RTE 60 - CONNECTOR CLOSURE - 07/13/2026 THRU 11/20/2026, 2100 TO 0600 HRS NIGHTLY
SUN-THURS NIGHTS
E/B 060 FROM ETIWANDA AVE UC TO RUBIDOUX BLVD OC - MAINLINE CLOSURE - 10/25/2026 THRU 11/13/2026,
2300 TO 0400 SUN-THURS NIGHTS
PILOT CAR
"""
SD = HEAD + """ORIGIN: I-8 @ AZ State Line DESTINATION: 16945 Camino San Bernardo, San Diego, CA 9212
AUTHORIZED HIGHWAYS (City and/or County permits may be required whenever the * is shown in the route.)
* from AZ LINE 8 - 008W - 015N - to CAMINO DEL NORTE exit (CAMINO DEL NORTE W/B OFF RAMP exit
number 22) *
PILOT CAR
"""
JOB = HEAD + """ORIGIN: 40600 Co Rd 18C, Woodland, CA 95776 DESTINATION: I-40 AZ State Line
AUTHORIZED HIGHWAYS (City and/or County permits may be required whenever the * is shown in the route.)
* from CO RD 18C - 113S - 005S - 113S - 080W - 680S - 580E - 005S - 046E - 099S - 058E - 015N -
040E - to AZ LINE 40 exit *
PILOT CAR
"""


def roads(steps):
    return [s["road"] for s in steps if s["road"]]


def test_route_numbers():
    assert X.ca_route("005") == "I-5"
    assert X.ca_route("101") == "US-101"
    assert X.ca_route("060") == "CA-60"
    assert {"I5", "ST113", "US101"} <= X.roads_in_text("STATE OF CALIFORNIA\nfrom X - 005S - 113S - 101N - to Y")


def test_el_with_closures():
    steps, o, d, notes = R.parse_ca(EL)
    assert o == "I-40 @ AZ Line" and d.startswith("10800 San Sevaine Way")
    assert roads(steps) == ["I-40", "I-15", "CA-60"]
    assert steps[-1]["flags"] == ["ramp"]
    assert sum("CLOSURE" in n for n in notes) == 2


def test_exit_number_across_lines():
    steps, *_ = R.parse_ca(SD)
    assert roads(steps) == ["I-8", "I-15"]
    assert steps[-1]["exit"] == "22"


def test_long_route_wrapped():
    steps, o, d, _ = R.parse_ca(JOB)
    assert steps[0]["flags"] == ["county_road"] and steps[0]["road"] is None
    assert roads(steps) == ["CA-113", "I-5", "CA-113", "I-80", "I-680", "I-580", "I-5",
                            "CA-46", "CA-99", "CA-58", "I-15", "I-40"]
    assert d == "I-40 AZ State Line"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
