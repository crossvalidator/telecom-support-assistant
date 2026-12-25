"""The questions the retrieval eval asks, written by hand from the tech support manual.

Each question was written from one section (its ``source``), in the words a
customer or an agent would use and avoiding the section's own terms where a
person would. ``also`` lists other sections that answer the question as well:
the manual repeats itself, so a search that returns one of those has not
failed. Sections are named by their anchor, the part of a reference's link
after ``#``.

``NOT_COVERED`` are questions the manual has nothing on. A search for one
should return nothing.

The answers are a person's judgement, made once. A miss in the report is to
be read before it is believed: the fault may be the search or the label.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Question:
    text: str
    source: str
    also: tuple[str, ...] = ()

    @property
    def accepted(self) -> tuple[str, ...]:
        return (self.source, *self.also)


# Short names for the sections that are listed often.
DIAGNOSTICS = "diagnostic-actions-read-only"
FIXES = "fix-actions-writemodify"
SERVICE_CAUSES = "common-service-issues-and-their-causes"
SERVICE_CHECK = "diagnosing-service-issues"
PLANE = "airplane-mode"
PLANE_DATA = "airplane-mode-1"
SIM = "sim-card-issues"
APN = "incorrect-apn-settings"
SUSPENSION = "line-suspension"
DATA = "understanding-and-troubleshooting-your-phones-mobile-data"
DATA_CAUSES = "common-mobile-data-issues-and-causes"
DATA_CHECK = "diagnosing-mobile-data-issues"
DATA_OFF = "mobile-data-disabled"
ROAMING = "addressing-data-roaming-problems"
SAVER = "data-saver-mode"
VPN = "vpn-connection-issues"
LIMIT = "data-plan-limits-reached"
MODE = "optimizing-network-mode-preferences"
MMS = "understanding-and-troubleshooting-mms-picturevideo-messaging"
MMS_NEEDS = "prerequisites-for-mms"
MMS_CAUSES = "common-mms-issues-and-causes"
MMS_CHECK = "diagnosing-mms-issues"
MMS_BASICS = "ensuring-basic-connectivity-for-mms"
MMS_NETWORK = "unsuitable-network-technology-for-mms"
MMSC = "verifying-apn-mmsc-url-for-mms"
WIFI_CALLING = "investigating-wi-fi-calling-interference-with-mms"
PERMISSIONS = "messaging-app-lacks-necessary-permissions"

QUESTIONS: tuple[Question, ...] = (
    # Introduction
    Question("what kinds of phone problems can you help me with", "introduction"),
    Question("will you try everything yourself before passing me to a person", "introduction"),
    Question("which topics does the support guide cover", "introduction"),
    # What the user can do on their device
    Question("what can I do myself on my handset to help sort this out", "what-the-user-can-do-on-their-device", (DIAGNOSTICS, FIXES)),
    Question("which things am I able to check or change on my own phone", "what-the-user-can-do-on-their-device", (DIAGNOSTICS, FIXES)),
    Question("will you walk me through things to do on the phone", "what-the-user-can-do-on-their-device", (DIAGNOSTICS, FIXES)),
    # Diagnostic actions
    Question("how can I see how many bars I have", DIAGNOSTICS, (SERVICE_CHECK,)),
    Question("is there a way to measure how fast my internet is", DIAGNOSTICS, (DATA_CHECK,)),
    Question("how do I find out which apps are on my phone and what they are allowed to access", DIAGNOSTICS),
    Question("how do I see whether I'm on the wireless network at home and how strong it is", DIAGNOSTICS),
    # Fix actions
    Question("how do I restart my phone to clear a glitch", FIXES),
    Question("how do I switch wifi off and on again", FIXES),
    Question("can I turn bluetooth and everything wireless off in one go", FIXES, (PLANE,)),
    Question("how do I let an app use my camera or location", FIXES),
    # Cellular service: overview
    Question("what do I need for calls and texts to work at all", "understanding-and-troubleshooting-your-phones-cellular-service"),
    Question("what does it mean when my phone says it has service", "understanding-and-troubleshooting-your-phones-cellular-service"),
    Question(
        "my phone can't ring anyone or text anyone, where do we start",
        "understanding-and-troubleshooting-your-phones-cellular-service",
        (SERVICE_CAUSES, SERVICE_CHECK),
    ),
    # Common service issues
    Question("why would my phone suddenly have no signal at all", SERVICE_CAUSES, (PLANE, SIM)),
    Question("what are the usual reasons a phone can't connect to the network", SERVICE_CAUSES),
    Question("could an unpaid bill be why my phone stopped working", SERVICE_CAUSES, (SUSPENSION,)),
    # Diagnosing service issues
    Question("how can you tell whether my phone is actually connected to the network", SERVICE_CHECK, (DIAGNOSTICS,)),
    Question("what should I look at on the top of my screen to see if I have reception", SERVICE_CHECK, (DIAGNOSTICS,)),
    Question("how do we confirm it's a signal problem", SERVICE_CHECK),
    # Airplane mode
    Question("there's a little plane icon at the top of my screen and nothing works", PLANE, (PLANE_DATA,)),
    Question("I think I switched on flight mode by accident, how do I get my signal back", PLANE, (PLANE_DATA,)),
    Question("all my wireless connections have been off since I got off the plane", PLANE, (PLANE_DATA,)),
    # SIM card
    Question("my phone says no card inserted", SIM),
    Question("I typed the wrong code too many times and now the phone is blocked", SIM),
    Question("the little chip from my carrier isn't being recognised", SIM, (FIXES,)),
    # APN settings
    Question("my access point details look wrong, how do I put them back to default", APN, (MMSC, FIXES)),
    Question("I changed some network connection settings and now nothing connects", APN, (SERVICE_CAUSES,)),
    Question("do I need to restart after resetting my carrier settings", APN, (MMSC,)),
    # Line suspension
    Question("my number has been cut off by the company", SUSPENSION),
    Question("my service was stopped because I didn't pay, can you turn it back on", SUSPENSION, (SERVICE_CAUSES,)),
    Question("my contract ended and now the phone has no service", SUSPENSION),
    # Mobile data: overview
    Question("I can't get online when I'm away from wifi", DATA, (DATA_CAUSES, DATA_OFF, "what-is-mobile-data")),
    Question("my internet only works at home on the router, not when I'm out", DATA, (DATA_CAUSES, DATA_OFF)),
    Question("where do I start with internet problems on my phone", DATA, (DATA_CAUSES, DATA_CHECK)),
    # What is mobile data
    Question("what do the 4G and LTE letters at the top of my screen mean", "what-is-mobile-data"),
    Question("what lets me browse and stream when I'm not on wifi", "what-is-mobile-data", (DATA,)),
    Question("what does the letter E next to my signal bars mean", "what-is-mobile-data"),
    # Prerequisites for mobile data
    Question("do I need signal for the internet to work on my phone", "prerequisites-for-mobile-data"),
    Question("I have no bars and no internet, which do I fix first", "prerequisites-for-mobile-data"),
    Question("can I get online on the cellular network without reception", "prerequisites-for-mobile-data"),
    # Common mobile data issues
    Question("what are the usual reasons the internet on a phone stops working", DATA_CAUSES),
    Question("I have full bars but no internet", DATA_CAUSES, (DATA_OFF,)),
    Question("why would web pages be slow on my phone even with good reception", DATA_CAUSES, (SAVER, VPN, MODE, DATA_CHECK)),
    # Diagnosing mobile data issues
    Question("how do you check whether my internet connection is actually working", DATA_CHECK, (DIAGNOSTICS,)),
    Question("what counts as a slow connection", DATA_CHECK),
    Question("the test says no connection, what does that mean", DATA_CHECK),
    # Airplane mode, under mobile data
    Question("no internet and there's a plane symbol showing", PLANE_DATA, (PLANE, DATA_CAUSES)),
    Question("I can't browse since I turned on flight mode", PLANE_DATA, (PLANE, DATA_CAUSES)),
    Question("is flight mode why my data stopped", PLANE_DATA, (PLANE, DATA_CAUSES)),
    # Mobile data disabled
    Question("I think I switched off cellular internet by mistake, how do I turn it back on", DATA_OFF, (FIXES,)),
    Question("the internet switch in my settings is off", DATA_OFF, (DATA_CAUSES,)),
    Question("apps only load on wifi, I may have turned something off", DATA_OFF, (DATA_CAUSES,)),
    # Data roaming
    Question("I'm on holiday in Spain and can't get online", ROAMING, (DATA_CAUSES,)),
    Question("my internet stopped the moment I crossed the border", ROAMING, (DATA_CAUSES,)),
    Question("can I use the internet on my phone in another country", ROAMING, (FIXES,)),
    # Data saver
    Question("apps don't refresh in the background unless I open them", SAVER, (DATA_CAUSES, DIAGNOSTICS)),
    Question("I turned on something to use less data and now everything is slow", SAVER, (DATA_CAUSES, FIXES)),
    Question("how do I stop my phone limiting how much internet apps use", SAVER),
    # VPN
    Question("my internet is slow when I'm connected through my company's secure tunnel", VPN, (DATA_CAUSES,)),
    Question("the app that hides my location makes browsing very slow", VPN),
    Question("should I turn off my private network connection to speed things up", VPN, (DATA_CAUSES, FIXES)),
    # Data plan limits
    Question("I think I ran out of gigabytes this month", LIMIT, (DATA_CAUSES,)),
    Question("can I buy extra internet for the rest of the month", LIMIT),
    Question("my internet stopped near the end of my billing month", LIMIT, (DATA_CAUSES,)),
    # Network mode
    Question("my phone only shows 3G even though I have a 5G phone", MODE, (DATA_CAUSES,)),
    Question("how do I make my phone use the fastest network", MODE, (FIXES,)),
    Question("my phone is stuck on an old slow network type", MODE, (DATA_CAUSES, MMS_NETWORK)),
    # MMS: overview
    Question("I have trouble with messages that have video or audio in them", MMS, (MMS_CAUSES,)),
    Question("pictures in texts aren't working, where do we start", MMS, (MMS_CAUSES, MMS_CHECK)),
    Question("can you help with multimedia messages", MMS, ("introduction",)),
    # What is MMS
    Question("what is used when I text a photo to a friend", "what-is-mms"),
    Question("what's the difference between a normal text and one with a picture", "what-is-mms"),
    Question("is a picture message the same thing as a text", "what-is-mms"),
    # Prerequisites for MMS
    Question("do I need internet on my phone to send a photo by text", MMS_NEEDS, (MMS_BASICS, MMS_CAUSES)),
    Question("does my connection have to be fast for picture messages", MMS_NEEDS),
    Question("what has to be working before picture messages will send", MMS_NEEDS, (MMS_BASICS, MMS_CAUSES)),
    # Common MMS issues
    Question("why won't my photos send by text", MMS_CAUSES),
    Question("what usually stops picture messages from going through", MMS_CAUSES),
    Question("group chat videos never arrive on my phone", MMS_CAUSES, (MMS,)),
    # Diagnosing MMS issues
    Question("how can you check whether my phone is able to send picture messages", MMS_CHECK, (DIAGNOSTICS,)),
    Question("is there a test for picture messaging", MMS_CHECK, (DIAGNOSTICS,)),
    Question("how do we confirm the picture message problem", MMS_CHECK),
    # Basic connectivity for MMS
    Question("I can't send photos, and now that I think of it websites don't load either", MMS_BASICS, (MMS_NEEDS, MMS_CAUSES)),
    Question("should I check that I can make a call before fixing picture messages", MMS_BASICS, (MMS_NEEDS,)),
    Question("picture messages fail and my other apps can't get online", MMS_BASICS, (MMS_NEEDS, MMS_CAUSES)),
    # Network technology for MMS
    Question("my phone shows 2G and pictures won't send", MMS_NETWORK, (MMS_CAUSES,)),
    Question("do picture messages work on an old slow network", MMS_NETWORK, (MMS_CAUSES,)),
    Question("which network type do I need for sending videos by text", MMS_NETWORK),
    # MMSC URL
    Question("the message server address in my settings is blank", MMSC),
    Question("pictures won't send and someone said my carrier settings are missing an address", MMSC, (MMS_CAUSES, APN)),
    Question("what is the server that delivers picture messages", MMSC),
    # Wi-Fi calling
    Question("picture messages fail whenever calls go over my home internet", WIFI_CALLING, (MMS_CAUSES,)),
    Question("could calling over wifi be stopping my photos from sending", WIFI_CALLING, (MMS_CAUSES,)),
    Question("since I enabled calls over wireless, picture texts stopped", WIFI_CALLING, (MMS_CAUSES,)),
    # Messaging app permissions
    Question("my texting app says it isn't allowed to access my photos", PERMISSIONS, (MMS_CAUSES,)),
    Question("the messages app can't attach files from my gallery", PERMISSIONS, (MMS_CAUSES,)),
    Question("I denied the texting app some access when I installed it and now pictures won't send", PERMISSIONS, (MMS_CAUSES,)),
)

NOT_COVERED: tuple[str, ...] = (
    # Nothing to do with a phone.
    "what is the capital of Australia",
    "give me a recipe for lasagne",
    "who won the football last night",
    "how do I renew my passport",
    "translate good morning into French",
    "what time does the pharmacy close",
    "recommend a film for tonight",
    "how tall is Mount Everest",
    # About a phone or a telecom account, but not in the manual.
    "how do I set up my voicemail greeting",
    "my screen is cracked, can you repair it",
    "the battery drains in two hours",
    "how do I move my contacts to a new handset",
    "my home broadband router keeps dropping",
    "can I keep my number if I move to another company",
    "my bluetooth headphones won't pair",
)
