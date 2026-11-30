"""Rule-based sanitize before extract."""

import unittest

from app.services.transcript_sanitize import (
    collapse_extra_speakers,
    extraction_complete_update,
    is_two_party_source,
    raw_speaker_count,
    reconstruct_spelled_emails,
)


class ExtractionCompleteUpdateTests(unittest.TestCase):
    def test_extraction_persist_does_not_write_the_transcript(self):
        """The transcript is stored before extraction starts, so finishing must not touch it."""
        payload = extraction_complete_update(
            {"summary": "note"},
            processed_at="2026-08-21T12:00:00+00:00",
        )
        self.assertNotIn("transcript", payload)
        self.assertEqual(payload["status"], "pending_review")
        self.assertEqual(payload["extraction"]["summary"], "note")
        self.assertIsNone(payload["processing_started_at"])


class TwoPartySourceTests(unittest.TestCase):
    def test_call_recordings_are_two_party(self):
        self.assertTrue(is_two_party_source("hubspot_call"))
        self.assertTrue(is_two_party_source("vocify_call"))
        self.assertFalse(is_two_party_source("voice_memo"))
        self.assertFalse(is_two_party_source(None))


class TwoPartySpeakerCollapseTests(unittest.TestCase):
    def test_folds_third_speaker_into_two_parties(self):
        src = (
            "SPEAKER: S1\nHola, soy Dani de Vocify, te llamo por el concurso y el seguimiento.\n\n"
            "SPEAKER: S2\nSí, dime, estamos en ello y te confirmo fechas la semana que viene.\n\n"
            "SPEAKER: S3\nEl jueves de la semana del 24.\n\n"
            "SPEAKER: S1\nPerfecto, lo apunto y te escribo.\n"
        )
        self.assertEqual(raw_speaker_count(src), 3)
        out = collapse_extra_speakers(src)
        self.assertEqual(raw_speaker_count(out), 2)
        self.assertIn("El jueves de la semana del 24", out)
        self.assertNotRegex(out, r"\bS3\b")


class SpelledEmailReconstructionTests(unittest.TestCase):
    def test_spanish_letter_by_letter_gmail(self):
        src = "DE, A, ENE, I, ARROBA GMAIL PUNTO COM"
        self.assertIn("dani@gmail.com", reconstruct_spelled_emails(src, "es"))

    def test_spanish_v_is_uve_never_be(self):
        uve = reconstruct_spelled_emails(
            "JOTA, A, UVE, I, E, ERRE, PUNTO, UVE, A, ELE, ELE, E, ARROBA GMAIL PUNTO COM",
            "es",
        )
        self.assertIn("javier.valle@gmail.com", uve)
        be = reconstruct_spelled_emails("BE, E, ARROBA GMAIL PUNTO COM", "es")
        self.assertIn("be@gmail.com", be)
        self.assertNotIn("ve@gmail.com", be)

    def test_initial_plus_lastname_across_speaker_gap(self):
        src = (
            "el correo es f Gallardo.\n\n"
            "SPEAKER: S2\n"
            "Ok. Arroba Ascale punto es, imagínate. Arroba Ascale punto es."
        )
        out = reconstruct_spelled_emails(src, "es")
        self.assertIn("fgallardo@ascale.es", out)
        self.assertNotIn("imaginate@ascale.es", out)

    def test_english_at_dot(self):
        src = "DEE AY EN EYE AT GMAIL DOT COM"
        self.assertIn("dani@gmail.com", reconstruct_spelled_emails(src, "en"))


if __name__ == "__main__":
    unittest.main()


def test_the_salesperson_is_in_the_glossary_as_the_salesperson_not_as_people():
    # Listed as "Ángel [person]", "Mejía [person]", the rep's surname was given to a contact also called Ángel (2026-11-30).
    from app.services.transcript_sanitize import prepare_transcript_for_extraction, role_hints_from_context

    transcript = "SPEAKER: S1\nHola, ¿Ángel? Soy Ángel de Movertis.\n\nSPEAKER: S2\nSí, dime, Ángel."
    _, glossary = prepare_transcript_for_extraction(
        transcript, [], {"contacts": {"firstname": "Ángel", "lastname": "Expósito"}},
        extra_names=["Ángel Mejía", "Movertis"], speakers_verified=True,
    )
    lines = glossary.splitlines()
    assert any(line.startswith("- Ángel Mejía [the salesperson") for line in lines)
    assert "- Mejía [person]" not in lines and "- Ángel Mejía [person]" not in lines
    assert "- Ángel Expósito [person]" in lines  # the CRM's contact stays a person
    assert "- Movertis [company]" in lines
    # Positional: a rep without a name never turns their company into the rep.
    assert role_hints_from_context({}, [None, "Movertis"]) == {
        "rep_name": "", "seller_company": "Movertis", "contact_name": "", "company_name": "", "deal_name": "",
    }
