"""Unit tests for tight wake-word matching (0 false positives across 20 phrases)."""

import unittest
from buggu.orchestrator import is_wake_phrase


class TestWakeWordTight(unittest.TestCase):
    FALSE_POSITIVES = [
        "book it for tomorrow",
        "google search python",
        "good morning everyone",
        "baggage claim is over there",
        "burger king order",
        "bubbly water please",
        "baku trip plan",
        "big deal bro",
        "hello everyone",
        "bye bye see you",
        "thank you so much",
        "open youtube now",
        "play this song",
        "what is this thing",
        "go to sleep now",
        "bogo offer today",
        "buku notes open",
        "bhai suno ek baat",
        "kya haal hai dost",
        "open chrome browser",
    ]

    TRUE_POSITIVES = [
        "Hey Buggu",
        "Hi Buggu, open YouTube",
        "Buggu pause the video",
        "बुग्गू यूट्यूब खोलो",
        "बग्गू क्या हाल है",
    ]

    def test_no_false_positives(self) -> None:
        for phrase in self.FALSE_POSITIVES:
            with self.subTest(phrase=phrase):
                self.assertFalse(is_wake_phrase(phrase), f"False positive on: {phrase!r}")

    def test_true_positives(self) -> None:
        for phrase in self.TRUE_POSITIVES:
            with self.subTest(phrase=phrase):
                self.assertTrue(is_wake_phrase(phrase), f"Missed wake phrase: {phrase!r}")


if __name__ == "__main__":
    unittest.main()
