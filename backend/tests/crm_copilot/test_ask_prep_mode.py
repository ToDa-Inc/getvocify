from app.api.ask import TurnRequest


def test_a_plain_turn_reads_as_typed():
    assert TurnRequest(client_turn_id="t", text="¿Qué tengo hoy?").for_model() == "¿Qué tengo hoy?"


def test_a_preparation_chat_tells_the_model_whose_preparation_it_is_and_never_carries_the_file_text():
    body = TurnRequest(client_turn_id="t", text="Te paso su propuesta", prep={"id": "895312914621", "name": "Carlos"},
                       attachments=[{"kind": "pdf", "payload": "JVBERi0=", "name": "propuesta.pdf"}])
    text = body.for_model([("propuesta.pdf", "Precio 69 € por comercial")])
    assert text.startswith("Te paso su propuesta")
    assert "contact_id 895312914621" in text and "prepare_contact" in text
    assert "propuesta.pdf" in text and "69 €" not in text  # the tool takes the file; the model never copies it


def test_outside_a_preparation_an_attached_file_is_read_into_the_question():
    body = TurnRequest(client_turn_id="t", text="Resúmelo", attachments=[{"kind": "text", "payload": "x", "name": "notas.txt"}])
    assert "Notas del cliente" in body.for_model([("notas.txt", "Notas del cliente")])


def test_the_reply_language_comes_from_the_reps_words_not_from_the_appended_context():
    from app.services.crm_copilot.language import reply_language

    body = TurnRequest(client_turn_id="t", text="Prepárala con lo que ya sabes de él", prep={"id": "1", "name": "Carlos"})
    assert reply_language(body.for_model().split("\n\n[", 1)[0]) == "es"
