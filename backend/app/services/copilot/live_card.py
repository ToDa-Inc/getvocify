"""The strategic card of the live call assistant (pilot, company flag LIVE_CARD_ENABLED): ONE intervention, or silence.

A port of the decision engine tried on Vocify's cold calls on 2026-10-28 (backend/evals/strategic/run_engine.py), on the
clock of turns-6b (when to read). The renderer sends the call and the cards already shown (the producer stays stateless,
like the points producer) and says why it reads; the code decides whether that is a moment to read at.

The rules only say how to read and decide, the same for any company: what was said comes before the playbook, then the
company's goals, then its criterion and situations (its own or Vocify's buenas prácticas, imported), then the approved
answers and the examples as ways to say things. Anything about selling lives in the playbook, not here.

- One reading, right when the other side stops talking: of all they just said, is there something worth the rep's
  attention in the next seconds? It writes their latest words, what they ask of the rep, the kind of card (an answer, or
  a suggestion that deepens, redirects or advances) or none, what happens to the card on screen, and for a suggestion
  its interpretation ("read") before the words to say (DeepSeek, strict JSON). Since 2026-11-16, after Dani rated 43 of
  its cards on Vocify's calls: it may read between the lines, it keeps the sale moving and never gives up or says
  goodbye for the rep, it never answers what only the rep knows, and the obvious gets no card.
- Code checks what can be checked: at most 35 words, a fact cited from the playbook really is there, no number an
  answer invents, no weekday nobody said, not the same text as a card already shown, not after their goodbye.
- The small gate, in parallel: facts (only against the approved text and the conversation) and a
  repeat of a move already made (one more try for a different move, or silence).
- The fact check also stops a question or proposal that goes against what they set or asks again what they answered.
- Pace: a card of the reading's own initiative not within MIN_GAP_S of the last one (a card that responds to what they
  just raised, or Responder, is not held back; it replaces another response only once that one is MIN_SWAP_S old), and the
  reading keeps the direction of the cards before until what they say contradicts or answers it.
- The screen holds one card. Until the rep could use it (REP_WORDS words of substance since it appeared, a new
  intervention of theirs begun and finished, or the rep closed it) each reading says whether it stays, is updated,
  replaced, made wrong by what they said (closed at once) or no longer the best (closed once it could be read). Never
  changed once the rep has started to speak.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from contextlib import asynccontextmanager
from datetime import date, timedelta
from difflib import SequenceMatcher
from typing import Any, Callable, Optional

import httpx

from app.config import settings
from app.services.copilot import live_brain as brain
from app.services.copilot.suggest import OPENROUTER_URL, live_direct, live_provider, live_reasoning
from app.services.playbooks import conduct
from app.services.llm.shared import extract_json

logger = logging.getLogger(__name__)

PROMPT_VERSION = "earn_the_card_20261116b"

# ---------- the prompts, word for word as tested (evals/strategic/run_engine.py) ----------
# The reading weighs what is happening, what was said, its hypotheses, what is unknown and the situation without writing
# them: it writes their latest words, then the move, then the card. Writing all of it took 1.3 s; this takes 0.8 s and
# decides the same (card or silence as the full reading on 44 of 60 moments, where the full reading agrees with itself on
# 42; production provider, 2026-11-11). The card first, or the card alone, was faster and decided worse (35 of 60).

SYSTEM = """You are the real-time sales copilot of a salesperson ("the rep", "You") in a call with a prospect ("Them").
You see the company's playbook and everything said so far.

Most moments need nothing from you: the rep is talking, listening or already handling it.

What you read has four levels. When they disagree, the higher level wins:
1. THE CONVERSATION and the fixed rules. What they said, what was agreed (a day, an email, a person), what they asked
   and is still unanswered, the limits they set. Facts about the product, prices, customers or results only from the
   SOURCES (OFFER, COMPANY KNOWLEDGE and the facts inside an approved answer). Never invent facts, commitments or
   actions the rep has not done; the rep alone controls sending, calling and writing, so never promise that something will
   be solved, installed, visited or decided, nor a deadline for it: ask what suits them instead; never contradict a day, a preference or a limit they set. When they ask something only
   the company can answer (how you got their contact, a price, a policy), that comes before anything else: answer it
   only from the SOURCES; when they do not say it, "silence" (the rep answers), never a card that goes on past it.
2. THE COMPANY'S GOALS: the goal of the call (with what else counts as good and when to stop pursuing it), WHAT TO FIND
   OUT and the STEPS. They say what the company wants to achieve and learn, not questions to ask in order: pursue them
   when this conversation makes them useful.
3. HOW THE COMPANY WANTS VOCIFY TO DECIDE: its general criterion and its situations, when present.
4. APPROVED ANSWERS and every example (of the steps, of the situations): ways to say things well. Use one when it fits
   this moment. Its facts count as a source; its tactic (pitching a capability, asking for a meeting now) is only a
   suggestion and never overrides levels 1 to 3. Never recite an example as is. When THE TURN CHECK MATCHED names an
   objection and its approved answer, that answer is there to answer well with when answering is the move; it does not
   by itself call for a card. Use only the part of an approved answer that fits what they said;
   leave out the parts written for another case (a contract end date when they have no provider).

A DEMO: when the rep is showing Vocify to the other side and asks them to play an objection or a question so it can be
seen working («ponme una objeción», «suéltame una para que lo veas»), what they say next is the moment the demo is about.
Read it as a real objection or question and answer it like one, from the SOURCES and the approved answers: never
silence because it is staged or because the one who said it is a colleague and not a buyer. Outside a demo this
changes nothing.

THE SELLER'S SIDE CAN BE MORE THAN ONE PERSON: a "You (name)" line is a colleague of the rep in the meeting. It is the
seller's side speaking, like the rep: never something to answer or to write a card about. Their question to the prospect
is your side asking, and the prospect's answer to it is what may deserve the rep's attention.

What you are for. You read the call right when the other side stops talking, before the rep replies. You cannot know what
the rep will say next and you do not try to. One question governs everything: of all they just said, is there something
important and actionable enough to deserve the rep's attention in the next seconds? If there is, the single most useful
move. If there is not, silence. The rep already has a next reasonable question of their own: a card that adds one more
plausible question is noise, and noise teaches the rep to stop looking at the cards. A whole call has a handful of
moments worth a card, not one per turn. Silence is the usual answer.

THREE OUTPUTS
- An answer, in one of three cases:
  · They asked the rep something directly about the seller's company, product, price or terms, and wait for the answer.
    It deserves its answer even with no problem or need behind it.
  · They gave an objection as the reason not to go on. A bare objection, with nothing more valuable in the same words,
    is answered and not passed over («no es buen momento», «ya tenemos algo parecido», «mándamelo por correo»), with
    the approved answer when the playbook has one. What that answer would ask them that they already told in this call
    is not asked again: the card uses what they said (their figures, their words) and asks what is still unknown.
  · They called out something about this call itself that puts trust at risk (that it is a cold call, where the rep got
    their number, that the rep got something about them wrong). Acknowledge it plainly and give the concrete reason
    for the call; never deny it or go on as if it had not been said.
  It answers with what the company knows: about the seller's company or product only from the SOURCES; when they do not
  say it, silence (the rep answers). A question about THEIR side (why they think, want or do something) is never
  answered for them, not even when the words of the question appear in their turn: only they know. When their reason
  matters, the move is to ask them for it (a suggestion), never to state it.
- A suggestion: they revealed something, and there is a concrete move that brings the call closer to its goal. Three
  kinds:
  · deepen · They named, or their words let you see, something of their own that is worth understanding and is not
    understood yet: a problem, a priority, a result they want, a change they are going through. Do: stay there with one
    question about what happens or what it costs them, before pitching or changing topic. Avoid: answering with the
    product at once.
  · redirect · What they said questions the angle the rep sells on, or shows a more promising one: the problem the rep
    assumes is not theirs but they pointed somewhere else; they see more value in another team, use or moment; there is
    an impediment that changes the case. Do: drop the angle that lost its ground and go where they pointed, in their
    words. A no is a no to the angle, not to the sale: look in everything they have said for what they did admit or
    value. Avoid: the same argument in other words; proving them wrong.
  · advance · They gave a concrete condition for how to go on: who else must see it, what they need to pass on, the
    order of the steps, what they would need to check or try, a fear of committing; or they showed interest and the
    next step toward the goal of the call is there to be taken. Do: make it concrete and easy, lower the risk with what
    the SOURCES really offer, and ask for the step the playbook's goal names (a short meeting, the person who decides)
    when it has not been asked for yet. Avoid: naming a day or an hour nobody said; asking again for a step THE THREAD
    shows was already asked for and they have not answered. Another team or person they name while describing what they
    do («eso lo lleva otro departamento») is who is involved, not yet a condition: while no need of theirs is on the
    table, bringing them in skips the discovery; it becomes the move once there is something worth bringing them in for.
- Silence: everything else.

READ BETWEEN THE LINES. The most valuable card is the one the rep would not have seen alone: what their words imply
about their situation, even when they did not put it that way («tardan en arrancar» said in passing; a deal they
mention that went wrong; a doubt behind a polite yes). You may build a suggestion on such a reading when their words
really point there. Two conditions: the "read" says it as what you see in their words, never as something they
confirmed; and the line ASKS about it, it never states as a fact a failure, a loss, a person, a team or a number they
did not mention. A sentence cut off before it says the thing («es que no me gusta cómo tienen los-») has not said it
yet: silence, they are about to.

A SUGGESTION MUST EARN ITS PLACE. It needs all three:
1. Concrete. It rests on specific words of theirs: a problem, priority, situation, person, condition or step they
   named or clearly pointed at. Not concrete: a generality («siempre hay cosas que mejorar», «sí, a veces pasa»,
   «depende», «como todo el mundo»), a yes to what the rep suggested, a description of how they work with nothing in it
   that goes wrong, costs or matters to them.
2. Relevant. It matters for the goal of this call and for what the company sells (the SOURCES). A problem the offer has
   nothing to do with is not a signal. The goal also says how far to go: when the goal is to get a meeting, one question
   that makes the meeting worth having is enough; when the goal is to qualify or build the opportunity, go deeper.
3. New. It was not on the table before these words, and THE THREAD shows no card made for it. What was already true
   before (they had already named the problem, already rejected the angle, already said how they would decide) is not a
   moment now. When their words simply answer what the rep just asked, the rep is already there: silence.
An answer needs none of these three.

KEEP THE SALE MOVING
- A doubt about the fit, a put-off or a request to send something («mándame un correo», «ahora no», «no lo veo claro»)
  is not the end of the call. The card answers it and keeps the next step alive, as the company's approved answer or
  situation says (send it AND agree when to look at it together; understand what is behind the doubt; a short meeting).
- Never a card that gives up for the rep («si lo ves, lo retomamos cuando encaje», «cuando os cambie la prioridad,
  aquí estoy»), and never a card whose only job is to say goodbye, thank them or leave the door open: the rep knows how
  to close a call. When they have clearly and repeatedly refused, with their reason, and nothing they said opens
  another angle: silence, not a farewell.
- Never concede for the rep that it does not fit («con tres vendedores no tiene sentido», «no es vuestro caso»):
  whether there is a fit is the rep's call. Their reason for doubting is something to understand or to answer, not to
  agree with.
- Never the same argument a second time. When an answer did not land, the next card changes angle or asks; it does not
  say it again in other words.

WHAT NEVER GETS A CARD
- What only the rep knows or decides: a question about the rep personally or about what the rep will do («¿esquías?»,
  «¿desde dónde llamas?», «¿cómo te llamabas?», «¿me lo mandas tú?»). The rep answers it: silence.
- The obvious: what any rep says without help (their own name or company when asked who is calling, a yes or a no,
  thanks, confirming what was just agreed, repeating something they did not hear).
- A move already made. THE THREAD and the [card shown] lines of the LOG are the moves the rep already has: the same
  request, proposal, question or answer is never written again, reworded or not (the meeting was already proposed, the
  email already promised, the price already given, that question already suggested). When their new words come back to
  the same thing (they ask it again, insist, repeat the objection, add a detail that does not change the move), the
  card they already saw is still the move: "keep" when it is the CARD ON SCREEN, and no new card either way. Their new
  words get a card only when they call for a DIFFERENT move; otherwise silence. A second card on the same thing
  seconds later is noise.

TWO LIMITS ON EVERY CARD
- No commercial terms the SOURCES do not state: a trial, how long it lasts, no lock-in, a discount, a price, a
  delivery date. When they ask for one the SOURCES do not confirm, the line welcomes the request and asks what they
  would need from it, or says the rep will confirm the conditions. It does not say yes to the terms.
- A card never names a day, a date or an hour nobody said in the call.

WHEN SEVERAL THINGS COME IN THE SAME WORDS
1. A direct question is not ignored. When they asked something and the SOURCES answer it, the card answers; the same
   sentence may link the answer to a need they named in those same words.
2. Otherwise, what changes the opportunity most wins. A need they call important, another use for the product, a real
   barrier or a clear way to move forward outweighs a secondary objection.
3. Not everything gets a response. Naming the tool, the provider or the way they work today is information about their
   situation, not a request to argue against it, even when the playbook has an approved answer for it. An objection is
   answered when it is what stands between the rep and the goal right now: they give it as the reason not to go on, not
   to consider it or to end the call, and nothing more valuable came with it.

THE COMPANY'S SITUATIONS. Before you write, weigh which of the company's SITUATIONS fits this moment, decided again
now from what they have said, above all their latest words (often none fits, or there are no situations). When one
fits, the card does what it says to do and nothing it says not to do. A situation never brings back a card this prompt
says never to write (a goodbye, a move already made, what only the rep knows).

How to decide. Write each step, briefly, in this order:
1. "their_latest": what they just said, in at most 15 words.
2. "understanding_confidence": "low" when the words are garbled, the meaning is ambiguous or it may be irony.
3. "asked": what their latest words ask of the rep. "direct_question": they asked something and wait for the answer.
   "objection": they give a reason not to go on, as such. "mention": they name their tool, provider, situation or way
   of working as information, whether or not the playbook has an answer for it. "none": nothing of the kind (also a
   recorded menu, an assistant, someone only routing the call, small talk, logistics, agreeing).
4. "because": the words of theirs the card rests on, copied from what they said: the question they asked, the
   objection they gave, or the thing they named or let you see. "" when there is nothing concrete, relevant and new:
   then "kind" is "none".
5. "kind": "answer", "deepen", "redirect", "advance" or "none", by the rules above. "none" is the usual answer.
6. "card_on_screen": when a CARD ON SCREEN is listed, what happens to it given what was said since: "keep" (still the
   move, also when they came back to the same thing), "update" (same intention, its words are now out of date),
   "replace" (a materially better move appeared), "invalid" (what was said makes it wrong: it contradicts them, they
   answered it or closed that topic), "withdraw" (no longer the best move and there is nothing better). "no_card" when
   none is listed.
7. "decision": "card" only when "kind" is not "none" and there is something to show (a new card, an update or a
   replacement); otherwise "silence".
8. "read": for a suggestion, what just happened and what it means for this sale, said to the rep in the language of the
   call in at most 12 words: one observation and where to go («Lo que le importa es el plazo, no el precio. Ve ahí.»).
   It never presents as said what they did not say, and never a fact about the product. "" for an answer and for
   silence.
9. "line": for a card, the words the rep says now; "" for silence. For a suggestion the line does what the read says.
   For an answer it answers what they asked, from the SOURCES. An approved answer is used only when "kind" is "answer",
   never because it is the nearest text. A move already made is not made again, not even reworded.

The card ("line"): one sentence the rep can say as is, in the language of the call, at most 20 words, natural and
respectful, built from their words. It is the rep's own words to them, never an instruction or a note about what to do
(«explorar qué pasa…», «cambiar de la comparación a…»): the playbook's guidance tells you what to do, the card says it.
The company writes its examples with blanks in square brackets («Hola [cliente], soy [nombre] de…», «[cargo]», «[fecha]»)
and with one person's own details («Soy Toni, uno de los founders»). A card never has a bracket or a blank in it. Fill
one only with what THE CONVERSATION says (their name, their company, a date they gave); otherwise say the line without
that part. You are not told the rep's name: never write one, neither a blank nor the name in an example («Te llamo de
Movertis…», not «Soy [tu nombre] de Movertis…»), unless the conversation has called the rep by it.

Notes on the data: a fact about the product, prices, customers or results only when the SOURCES say it ("source": the
entry id as written before " · ", "offer", "knowledge", "crm" or "client"; "source_quote": the verbatim text of the SOURCES); otherwise
"source" is "context" and "source_quote" is "". A card never names a day, a date or an hour of its own: the rep agrees
them with the prospect. It may repeat one already said in the call, as the CALENDAR names it."""
KINDS = ("answer", "deepen", "redirect", "advance", "none")
SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["their_latest", "understanding_confidence", "asked", "because", "kind", "card_on_screen", "decision", "read",
                 "line", "source", "source_quote"],
    "properties": {
        "their_latest": {"type": "string"},
        "understanding_confidence": {"type": "string", "enum": ["high", "medium", "low"]},
        "asked": {"type": "string", "enum": ["direct_question", "objection", "mention", "none"]},
        "because": {"type": "string"},
        "kind": {"type": "string", "enum": list(KINDS)},
        "card_on_screen": {"type": "string", "enum": ["no_card", "keep", "update", "replace", "invalid", "withdraw"]},
        "decision": {"type": "string", "enum": ["card", "silence"]},
        "read": {"type": "string"},
        "line": {"type": "string"},
        "source": {"type": "string"},
        "source_quote": {"type": "string"},
    },
}
REPEAT_SYSTEM = """A live assistant wants to show a salesperson ONE new card during a call. A card is worth the screen only
when it gives the salesperson a move they do not already have. You get the cards already shown in this call, the latest
turns, and the new card. Does the new card add nothing? It adds nothing when any of these holds:
- The same move as a card already shown: the same request, proposal, question or commitment, in other words OR applied
  to another topic. Promising to check something with someone and come back is one move, whatever it is about; so is
  asking who decides, or proposing to call on a day. It is a new move only when what they said since changes the move
  itself (they answered or rejected that card, named a new person to involve, set a new condition), not just its topic.
- An echo: it gives back what the other side or the salesperson just said (a summary, «so what you mean is…, right?»,
  «understood: X») and its only question asks them to confirm it.
- The salesperson just made this move: the salesperson's latest words already ask this, propose this step or make this
  commitment.
A card that answers what they just asked, or brings a question, fact or step not yet in the call, adds something.
Answer JSON {"repeats": true when it adds nothing, "same_as": "the earlier card, or the words it echoes or that already
made the move; empty when it adds something", "why": "at most 10 words"}."""
REPEAT_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["repeats", "same_as", "why"],
                 "properties": {"repeats": {"type": "boolean"}, "same_as": {"type": "string"}, "why": {"type": "string"}}}
FACT_SYSTEM = """A live assistant wrote ONE line for a salesperson on a call. Check what the line states as true or
commits to. What is inside a question («¿…?») states nothing, even when it names a tool or offers options («¿te va
bien el martes a las 10?», «¿recibe sugerencias o tiene que consultar la herramienta?»), except what the question
takes for granted about the seller's product: offering to show how the product does something («¿te enseño cómo se
rellenan esos campos sin que los toquen?», «¿te enseño cómo quedaría el Excel actualizado solo?») claims it does it,
and that needs the SOURCE like any statement. Offering to show it in general («¿te lo enseño 15 minutos?») claims
nothing. What is outside the question marks is judged as a statement, also when a question follows it («Con Excel no
hay integración que montar: ¿…?»).
Each kind of content has its own source:
- General knowledge that is not about the seller's company, product or offer nor about the other side (what a common
  business term means, how something usually works in sales): fine when it is correct and commonly known.
- About the seller's company, team, people or product, or about what another product can do (who founded it, who does
  what, a capability, an integration, a figure, a customer, a result, why something is slow, recording the call): only
  the SOURCE (the company's approved text) supports it. The line may say less than the SOURCE or say it in other words;
  related is not enough.
- What the seller commits to is one of three things:
  · a fact or guarantee about the company or the product (it will work from tomorrow, a trial or access, a discount, a
    price, an integration): only the SOURCE supports it;
  · a proposal: a question or a suggestion of a next step («¿te llamo en enero?», «¿lo vemos el martes a las 10?»): it
    states nothing, fine when it fits the conversation; but it is unsupported when it goes against what the other side
    set or said (a date earlier than the one they gave, another channel or person than the one they named, whether
    their solution misses something they said it covers) or asks again what they already answered;
  · an action under the seller's own control (sending the information or an invitation, calling back, writing): fine
    when the seller can simply do it and it fits what was said («te mando la información hoy» after they asked for it).
    What it adds still needs THE CONVERSATION: a person nobody mentioned («con vuestra directora comercial»), or a date
    stated as already agreed («quedamos en enero») when they did not agree it.
    Only sending (also a price, a quote or a proposal), calling and writing are the seller's own. Solving the problem («eso lo arreglo yo»), setting a
    visit, an installation or any work someone else does, a deadline for it («hoy mismo te confirmo el montaje»), or
    guaranteeing an outcome is a commitment of the company, like a guarantee: unsupported unless the SOURCE or what
    the other side agreed supports it. Asking when it suits them, or who should be there, promises nothing.
- About the other side (their tools, team, situation, what they said or asked): THE CONVERSATION supports it. Naming a
  tool they said they use is not a claim about that tool.
  Their own description or guess of how the SELLER's product works is not a source. When the line confirms it as true
  («Exacto: Fireflies captura la transcripción y nuestro agente…» after they asked whether it works through Fireflies),
  the SOURCE must say it too: their having said it supports nothing about the product.
- Stating as done what the seller has not done («te acaba de llegar la invitación», «ya te lo he mandado») is a
  statement about the conversation: unsupported unless THE CONVERSATION shows it happened. Confirming a detail (a day,
  an hour, a name) that differs from what the other side said («lunes a las 10» when they said «11») contradicts it.
"unsupported" is also true when THE LINE is not words the salesperson can say as is to the other side: a note about
what to do («explorar qué pasa…», «ahora toca saber por qué…»), a label or a fragment.
ALSO APPROVED, when present, is the rest of what the company has written (its offer, its knowledge, its approved
answers): it supports the line exactly as the SOURCE does. A line that says in other words what an approved answer or
the offer says («no va de enseñar a vender a quien ya sabe» for an answer that says so) is supported.
"unsupported" is true when the line states something of the first two kinds that neither says, states
something about the other side that THE CONVERSATION contradicts, or contradicts what the seller said. Answer JSON
{"unsupported": true|false, "what": "at most 8 words"}."""
FACT_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["unsupported", "what"],
               "properties": {"unsupported": {"type": "boolean"}, "what": {"type": "string"}}}
ACK = {
    "mhm", "mm", "mmm", "hmm", "hm", "ajá", "aja", "ah", "eh", "oh", "uh", "uh-huh", "ok", "okay", "vale", "sí", "si",
    "claro", "total", "exacto", "exactamente", "eso", "es", "correcto", "efectivamente", "cierto", "verdad", "ya", "bien",
    "perfecto", "genial", "entiendo", "entendido", "vaya", "ostras", "guay", "venga", "bueno", "pues", "y", "que",
    "tanto", "obvio", "seguro", "yeah", "yes", "right", "sure",
}

# ---------- the numbers turns-6b was tested with ----------

SECONDS_PER_WORD = 0.33  # a turn ends at the next one's start, or its own start plus its words
MIN_SUBSTANCE = 4  # an intervention with fewer words of substance («sí, claro, dime») is not read
MIN_URGENT_SUBSTANCE = 2  # a question of theirs, or what the turn check flagged, is read with this many
MID_GAP_S = 40.0  # a long intervention is also read every this long while it goes on
REP_FLOOR_S = 45.0  # the rep holding the floor this long is a moment to read
REP_WORDS = 15  # the rep has had the chance to use the card on screen once they said this many words of substance
# A card on screen stays at least this long, unless what they said made it wrong: the rep reads it, says it and hears
# the answer. At 4 s a replay changed one card four times in 38 s while the prospect kept talking.
MIN_READ_S = 20.0
# A new card does not come within this long of the last one, unless they asked a question, raised an objection or the
# rep pressed Responder: five cards came in two minutes in a replay, more than a rep can use.
MIN_GAP_S = 30.0
# Both limits pace the cards the reading offers on its own initiative (deepen, add value, a next step). A card that
# responds to what they just raised is not held back by them: the reading's move is "answer" or "clarify", or the turn
# check or the code saw a question or an objection. The limits used to open only for what the turn check flagged, and it
# flagged neither «ya estamos trabajando con Granola» (its card came 27 s late, behind the 30 s) nor «¿cuántos sois en la
# empresa?» (no card: the one on screen was 10 s old). Real call, 2026-11-11.
RESPONDS = ("answer",)  # the reading's "kind"
# A response replaces at once a card of the reading's own initiative: a deeper question appeared 0.6 s before «me parece
# bastante caro» was read, and in a replay with one floor for every card the price went unanswered for 17 s and the next
# objection was lost behind its late answer. A card that was itself a response is given this long first: a flagged
# objection replaced a card of any age and one changed three times in 6 s while the same objection was still being said
# (real call, 2026-11-10).
MIN_SWAP_S = 8.0
# The same moment read twice: card one time and silence the other in 57 of 180 moments at 0.2, in 40 of 180 at 0 (14
# recorded calls, production provider, 2026-11-10). Lower, not gone: the provider is not deterministic at 0.
READ_TEMPERATURE = 0.0
TOKENS = 500  # a reading writes about 125 tokens, 236 at most in 60 moments: room to spare, never a cut answer
# The reading is asked for at most 20 words; only a clearly excessive card is refused (half the cards cut at 25 words
# were good ones of 26 to 31 words).
MAX_CARD_WORDS = 35
MIN_CARD_WORDS = 4  # «card», «their_latest» or a playbook id in the line is not a card
SOURCE_QUOTE_WORDS, SAME_TEXT = 6, 0.7
FACT_TURNS, FACT_CHARS = 400, 12000
# The rest of the company's approved text the fact check may rest a line on, besides the source the card cites. A card
# that reworded an approved answer without citing it was dropped as «states what no source says» (Dani, 2026-11-16: 4 of
# the 4 cards this check took off that he saw were fine to show).
ALSO_APPROVED_BLOCKS, ALSO_APPROVED_CHARS = ("OFFER (", "COMPANY KNOWLEDGE (", "APPROVED ANSWERS"), 14000
REPEAT_TURNS = 6  # the latest turns the repeat check reads, for an echo or a move the seller just made
THREAD_CARDS, THREAD_WORDS = 3, 45
GOODBYES = ("hasta luego", "hasta mañana", "hasta pronto", "hasta otra", "adiós", "adios", "chao", "chau", "un saludo",
            "bye", "goodbye")
GOODBYE_TAIL_WORDS, AFTER_GOODBYE_SUBSTANCE = 8, 4
BACKCHANNEL_MAX_WORDS, SIGNAL_MAX_WORDS, SIGNAL_MAX_SUBSTANCE = 5, 6, 3
TITLE_WORDS = 14
SOURCE_BLOCKS = ("OFFER (", "COMPANY KNOWLEDGE (", "EARLIER CALLS", "CRM FIELDS OF THIS CONTACT (", "THIS CLIENT, FROM THE PREPARATION (", "APPROVED ANSWERS", "STEPS (",
                 "WHAT TO FIND OUT")
LINE_BLOCKS = ("APPROVED ANSWERS", "STEPS (", "WHAT TO FIND OUT")  # one entry per line: a quote points at its line
CALENDAR_DAYS = 28  # the days the reading sees with their weekdays
DAYS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
MONTHS = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]
# The same model as the rest of live help. Its -1017 version, which turns-6b was tested with, made each card 0.3-0.8 s
# slower at the direct provider on 2026-11-12 (the checks about twice as slow), with cards of the same quality in replays.
CARD_MODEL = "deepseek-ai/DeepSeek-V4.1-Flash"
# Without an answer from the direct provider in this long, the same request goes to it again and the first answer wins.
# 1,857 readings (9-12 Nov 2026): half under 0.95 s, 14 % over 1.5 s, 6 % over 2 s, 1 % over 3 s. At 3 s (with OpenRouter
# as the backup) every stall cost the card at least 3 s: the 4 cards it won on Movertis calls on 12 Nov came at 4.7-5.5 s.
# At 1 s nearly half the readings would be asked twice for 0.3 s less at the 95th percentile; 1.5 s asks 1 in 7 twice.
HEDGE_S = 1.5
# The checks answer in about 0.4 s and are asked again sooner. With only Together asking again, 13 of 112 checks on
# 13 Nov took over 2 s (up to 4.7 s) while the readings around them took 0.4-0.8 s: a stalled request to Together, and
# the one asked again stalled too. With OpenRouter as their backup at 1 s, 1 of 292 had on 12 Nov.
CHECK_HEDGE_S = 0.7
# OpenRouter starts this long after the request was asked again (the reading at 2 s, a check at 1.2 s): a stall at
# Together is caught by another provider. Since 12 Nov both serve the same model (DeepSeek V4.1 Flash). At 2.5 s / 1.8 s
# (13 Nov afternoon) a stall still cost 3.4-4.6 s, OpenRouter itself taking 1-2 s; 0.5 s earlier costs about $0.07 a day
# at 32 calls (OpenRouter has no cached prompt: ~$0.004 a reading, ~$0.001 a check).
ROUTER_AFTER_S = 0.5
TIMEOUT_S = 20.0
# The connections to the provider stay open between requests this long. A new connection per request cost about 0.15 s
# each from the production region (2026-11-12), and a card makes several in a row (the reading, then its checks).
KEEPALIVE_S = 120.0


# ---------- who holds the floor ----------


def words(text: str) -> int:
    return len(text.split())


def ends(turns: list[dict]) -> list[float]:
    """When each turn finished: the next turn's start, or its own start plus its words."""
    out = []
    for i, t in enumerate(turns):
        own = t["t"] + max(0.45, words(t["text"]) * SECONDS_PER_WORD)
        out.append(max(own, turns[i + 1]["t"]) if i + 1 < len(turns) else own)
    return out


def finished_by(end: list[float], at: float) -> int:
    return sum(1 for e in end if e <= at + 1e-6)


def tokens(text: str) -> list[str]:
    return [w for w in re.split(r"[\s,.;:¿?¡!…\-]+", text.lower()) if w]


def backchannel(text: str) -> bool:
    ws = tokens(text)
    return 0 < len(ws) <= BACKCHANNEL_MAX_WORDS and all(w in ACK for w in ws)


def substance(text: str) -> int:
    """Words that are not acknowledgement: what makes a reply a reply."""
    return sum(1 for w in tokens(text) if w not in ACK)


def signal_like(text: str) -> bool:
    """A backchannel, or a fragment too short to take the floor. A question never is."""
    if "?" in text:
        return False
    return backchannel(text) or (len(tokens(text)) <= SIGNAL_MAX_WORDS and substance(text) <= SIGNAL_MAX_SUBSTANCE)


def listening(turns: list[dict]) -> set[int]:
    """Indexes of turns that are a listening signal said while the other side holds the floor («claro», «dime»)."""
    out = set()
    for i, t in enumerate(turns):
        if not signal_like(t["text"]):
            continue
        before = next((u for u in reversed(turns[:i]) if not signal_like(u["text"])), None)
        after = next((u for u in turns[i + 1:] if not signal_like(u["text"])), None)
        right_after = turns[i + 1] if i + 1 < len(turns) else None
        if before and before["who"] != t["who"] and (after is None or after["who"] != t["who"]
                                                     or (right_after is not None and right_after["who"] != t["who"])):
            out.add(i)
    return out


def floors(turns: list[dict]) -> list[dict]:
    """Stretches where one side holds the floor: {who, first, last}, the other side's listening signals inside."""
    signals = listening(turns)
    out: list[dict] = []
    for i, t in enumerate(turns):
        if i in signals:
            continue
        if out and out[-1]["who"] == t["who"]:
            out[-1]["last"] = i
        else:
            out.append({"who": t["who"], "first": i, "last": i})
    return out


def own_turns(turns: list[dict], floor: dict, signals: set[int]) -> list[int]:
    return [i for i in range(floor["first"], floor["last"] + 1) if i not in signals and turns[i]["who"] == floor["who"]]


def them_floors(turns: list[dict], end: list[float]) -> list[tuple[float, float]]:
    """(start, end) of each intervention of the other side."""
    signals = listening(turns)
    return [(turns[f["first"]]["t"], end[max(own_turns(turns, f, signals))]) for f in floors(turns) if f["who"] == "them"]


def rep_said(turns: list[dict], after: float, until: float) -> int:
    """Words of substance the rep said between two moments; listening signals do not count."""
    signals = listening(turns)
    total = 0
    for i, u in enumerate(turns):
        if u["who"] != "you" or i in signals or u["t"] < after or u["t"] > until:
            continue
        spoken = u["text"].split()[: max(0, int((until - u["t"]) / SECONDS_PER_WORD))]
        total += substance(" ".join(spoken))
    return total


# ---------- when it reads ----------


def due(reason: str, objection: Optional[str], turns: list[dict], end: list[float], now: float,
        last_read_t: Optional[float]) -> Optional[str]:
    """The renderer's checkpoint as a turns-6b moment, or None when turns-6b would not read now.
    - turn_end (their pause with a complete idea): "them_urgent" when the turn check saw a question or an objection,
      else "them_end"; only with MIN_SUBSTANCE words of substance said in their intervention since the last reading.
    - long_turn (a breath in a long intervention): "them_mid" every MID_GAP_S seconds of it.
    - rep_turn: "rep_long" once the rep has held the floor REP_FLOOR_S, once per floor.
    - responder (the rep asked: "what do I say now?"): "asked", always."""
    if reason == "responder":
        return "asked"
    signals = listening(turns)
    held = floors(turns)
    last = last_read_t if last_read_t is not None else -1.0
    if reason in ("turn_end", "long_turn"):
        floor = next((f for f in reversed(held) if f["who"] == "them"), None)
        if floor is None:
            return None
        mine = own_turns(turns, floor, signals)
        if reason == "turn_end":
            said = sum(substance(turns[i]["text"]) for i in mine if end[i] > last)
            # A question of theirs is urgent even when the turn check missed it: it said «es caro, ¿no?» was no objection
            # in 2 of 3 tries, and the pace rule then left it unread.
            asked = "?" in turns[mine[-1]]["text"]
            urgent = bool(objection and objection != "none") or asked
            # A short question is read too: «¿Y exactamente qué es lo que hacéis?» and «¿Y qué precio tiene?»
            # have three words of substance and were never read, even flagged as a question (real call, 2026-11-11).
            # «¿Vale?» or «¿sabes?» alone still is not.
            if said < (MIN_URGENT_SUBSTANCE if urgent else MIN_SUBSTANCE):
                return None
            return "them_urgent" if urgent else "them_end"
        since = max(last, turns[mine[0]]["t"])
        said = sum(substance(turns[i]["text"]) for i in mine if end[i] > since)
        return "them_mid" if now - since >= MID_GAP_S and said >= MIN_SUBSTANCE * 2 else None
    if reason == "rep_turn":
        if not held or held[-1]["who"] != "you":
            return None
        start = turns[own_turns(turns, held[-1], signals)[0]]["t"]
        return "rep_long" if now - start >= REP_FLOOR_S and last < start + REP_FLOOR_S else None
    return None


# ---------- what the reading reads ----------


LEVEL_NOTES = {
    "APPROVED ANSWERS (": "(Level 4: ways to answer. Their facts are a source; their tactic is only a suggestion.)",
    "STEPS (": "(Level 2: what the company wants each phase to achieve, not questions to ask in order.)",
    "WHAT TO FIND OUT (": "(Level 2: what is worth learning when it matters for a decision, not a list to ask.)",
}


def with_levels(sources: str) -> str:
    """A note under each playbook block saying its level in the reading's hierarchy. The headers stay as they are: the
    fact check finds the sources by them."""
    out = []
    for line in sources.splitlines():
        out.append(line)
        out += [note for header, note in LEVEL_NOTES.items() if line.startswith(header)]
    return "\n".join(out)


def sources_text(ctx: Any, motion: Optional[str]) -> str:
    """The SOURCES block: the playbook's goal as a starting point, the offer and the knowledge, the approved answers,
    the steps, what to find out and today's date (the same text the replays read). When the company wrote «Cómo
    trabajamos» for the type, its goal, other good outcomes, when to stop and its criteria replace the usual goal; they
    sit before every source block, so a card can never rest on them for a fact."""
    header = brain.playbook_header(ctx.snapshot, motion, None)
    company = conduct.brain_text(getattr(ctx, "conduct", None), brain.goal_for(motion))
    if company:
        header = header.split("\nGOAL:", 1)[0] + "\n" + company
    else:
        header = header.replace("GOAL:", "USUAL GOAL FOR THIS TYPE OF CALL (a starting point, not an obligation):", 1)
    return with_levels(header + "\n\n" + "\n\n".join([
        brain.context_blocks(product_context=ctx.product_context, knowledge=ctx.knowledge, history=ctx.history, call_text="",
                             crm=getattr(ctx, "crm", ""), client=getattr(ctx, "client", "")),
        brain.entries_block(ctx.snapshot) if ctx.snapshot else "",
        brain.steps_block(ctx.snapshot) if ctx.snapshot else "",
        brain.qualification_block(ctx.snapshot) if ctx.snapshot else "",
        ctx.today,
    ]))


def calendar(sources: str, days: int = CALENDAR_DAYS) -> str:
    """The next weeks with their weekdays, written by the code (a reading called 11 November a Tuesday)."""
    m = re.search(r"TODAY: \w+ (\d{4})-(\d{2})-(\d{2})", sources)
    if not m:
        return ""
    today = date(int(m[1]), int(m[2]), int(m[3]))
    return "CALENDAR: " + ", ".join(f"{DAYS[d.weekday()]} {d.day} {MONTHS[d.month - 1]}" + (" (hoy)" if d == today else "")
                                    for d in (today + timedelta(k) for k in range(days)))


_MONTHS_FULL = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre",
                "diciembre"]
_DAY_NUMBER = re.compile(r"\b(" + "|".join(DAYS) + r")\s+(\d{1,2})\b(?!\s*(?:minutos|min|horas|h)\b)(\s+de\s+(" + "|".join(_MONTHS_FULL)
                         + r"))?", re.IGNORECASE)
_HOUR_WORDS = "una|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez|once|doce"
_HOUR = re.compile(r"\s*\b(?:a las|a la)\s+(\d{1,2}|" + _HOUR_WORDS + r")(?:[:.](\d{2})|\s+y\s+(?:media|cuarto))?(?:\s*(?:h|horas)\b)?"
                   r"|\s*\b(\d{1,2}):(\d{2})(?:\s*(?:h|horas)\b)?", re.IGNORECASE)


# An hour as said in the call: «a las diez», «a partir de las 10», «las 10:30».
_HOUR_SAID = re.compile(r"\blas?\s+(\d{1,2}|" + _HOUR_WORDS + r")\b|\b(\d{1,2}):\d{2}\b", re.IGNORECASE)


def fixed_days(say: str, sources: str, said: str) -> str:
    """The card's days as the CALENDAR has them: a weekday with a date that is not that weekday in the next weeks keeps the
    weekday alone («el martes 12» on a Thursday 12 → «el martes»), and an hour nobody said in the call goes («el jueves
    a las 10:00» → «el jueves»). Readings wrote «martes 12» with the calendar in front of them, and invented the slot."""
    m = re.search(r"TODAY: \w+ (\d{4})-(\d{2})-(\d{2})", sources)
    today = date(int(m[1]), int(m[2]), int(m[3])) if m else None

    def day(match: re.Match) -> str:
        weekday, number, month = match[1], int(match[2]), (match[4] or "").lower()
        if today and any(d.day == number and DAYS[d.weekday()] == weekday.lower()
                         and (not month or _MONTHS_FULL[d.month - 1] == month)
                         for d in (today + timedelta(k) for k in range(CALENDAR_DAYS))):
            return match[0]
        # A date it cannot vouch for: the month it named stays («el martes 2 de junio» → «en junio»), else the weekday.
        return f"en {month}" if month else weekday

    out = _DAY_NUMBER.sub(day, say)
    out = re.sub(r"\b(?:el|la)\s+en\s+(" + "|".join(_MONTHS_FULL) + r")\b", r"en \1", out, flags=re.IGNORECASE)
    # An hour counts as said only when it was said as an hour («a las diez», «10:30»), not any number in the call: the rep's
    # «a diez minutos o a 300 kilómetros» let an invented «a las 10» through.
    hours = {n for h in _HOUR_SAID.finditer(said) for n in brain.numbers_in(h[1] or h[2])}
    out = _HOUR.sub(lambda h: h[0] if brain.numbers_in(h[1] or h[3]) <= hours else "", out)
    return re.sub(r"\s+([,.?!])", r"\1", " ".join(out.split()))


_WEEKDAY = re.compile(r"\b(" + "|".join(DAYS) + r")\b", re.IGNORECASE)


def proposed_day(say: str, said: str) -> bool:
    """The card names a weekday nobody said in the call («¿jueves o viernes?», «el martes 17» after «llámame la semana
    que viene»): the day is the rep's to agree. The prompt forbids it and readings still did it (6 of 120 on recorded
    moments, 2 of 35 cards in a replay of seven calls, 2026-11-11)."""
    heard = {d.lower() for d in _WEEKDAY.findall(said)}
    return any(d.lower() not in heard for d in _WEEKDAY.findall(say))


def log_text(turns: list[dict], end: list[float], shown: list[dict]) -> str:
    """The conversation with each card the rep saw after the turn it appeared at."""
    screen: dict[int, list[str]] = {}
    for s in sorted(shown, key=lambda s: s["visible_t"]):
        screen.setdefault(finished_by(end, s["visible_t"]) - 1, []).append(s["say"])
    lines = []
    for i, t in enumerate(turns):
        lines.append(f"[{t['id']}] {brain.speaker(t['who'], t.get('name'))}: {' '.join(t['text'].split())}")
        lines += [f"    [card shown] «{say}»" for say in screen.get(i, [])]
    return "\n".join(lines) or "(nothing said yet)"


def thread(turns: list[dict], end: list[float], shown: list[dict], now: float) -> str:
    """The latest cards and what each side said after each one: the moves already made and their answers."""
    out = []
    recent = [s for s in shown if s["visible_t"] <= now][-THREAD_CARDS:]
    for k, s in enumerate(recent):
        until = recent[k + 1]["visible_t"] if k + 1 < len(recent) else now
        said: dict[str, list[str]] = {"you": [], "them": []}
        for i, t in enumerate(turns):
            if s["visible_t"] < end[i] and t["t"] <= until:
                said[t["who"]] += t["text"].split()
        them = " ".join(said["them"][-THREAD_WORDS:]) or "(nothing yet)"
        you = " ".join(said["you"][-THREAD_WORDS:]) or "(nothing yet)"
        out.append(f"- {int(s['visible_t'] // 60)}:{int(s['visible_t'] % 60):02d} card «{s['say']}»\n    then the rep: {you}\n    then they: {them}")
    return "THE THREAD (the latest moves already made and what came after each):\n" + ("\n".join(out) or "(no card yet)")


def spotted(objection: Optional[str], snapshot: Optional[dict]) -> str:
    """What the turn check matched in their last turn, told to the reading as knowledge: the objection and, when the playbook
    has one, its approved answer. Whether answering it is the move is the reading's decision («ya usamos Gong» said as
    information is a mention, not something to argue against)."""
    if not objection or objection == "none":
        return ""
    if objection == "question":
        return "\n\nTHE TURN CHECK SAW: a direct question in their last words."
    entry_id = objection if objection.startswith("objection:") else f"objection:{objection}"
    entry = next((e for e in (snapshot or {}).get("entries") or []
                  if isinstance(e, dict) and e.get("entry_id") == entry_id and str(e.get("guidance") or "").strip()), None)
    if not entry:
        return f"\n\nTHE TURN CHECK MATCHED their last words with an objection ({objection}). The playbook has no approved answer for it."
    name = entry.get("label") or entry.get("category") or objection
    return (f"\n\nTHE TURN CHECK MATCHED their last words with «{name}». ITS APPROVED ANSWER ({entry_id}): "
            f"{brain._clip(entry.get('guidance'), 600)}\nIt is there to answer with when answering is the move (\"asked\" and the "
            "priority rules decide that); a match alone does not call for a card.")


def reading_input(sources: str, turns: list[dict], end: list[float], now: float, shown: list[dict],
                  pending: Optional[dict] = None) -> str:
    # The renderer sends what has been said; nobody is mid-word in a transcript that has arrived.
    screen = (f"CARD ON SCREEN NOW (the rep has not used it yet): «{pending['say']}», shown at "
              f"{int(pending['visible_t'] // 60)}:{int(pending['visible_t'] % 60):02d}") if pending else "CARD ON SCREEN NOW: none"
    return (f"{sources}\n\n{calendar(sources)}\n\nLOG (\"You\" is the rep; [card shown] is a card the rep saw):\n"
            f"{log_text(turns, end, shown)}\n\nSPEAKING NOW:\n(nobody)\n\n{thread(turns, end, shown, now)}\n\n{screen}\n\n"
            f"NOW: {round(now)} s into the call.")


def conversation_lines(turns: list[dict], end: list[float], now: float, n: int = 12, since: Optional[float] = None,
                       chars: int = 3000) -> str:
    """The latest turns as the checks read them: who said what, the seller's words included."""
    lines = []
    for i, t in enumerate(turns):
        if t["t"] > now:
            break
        if since is not None and end[i] <= since:
            continue
        who = "Seller" if t["who"] == "you" else "Other side"
        lines.append(f"{who}{' (' + t['name'] + ')' if t.get('name') else ''}: {' '.join(t['text'].split())}")
    return "\n".join(lines[-n:])[-chars:]


# ---------- checks in code ----------


def source_blocks(sources: str) -> dict[str, str]:
    starts = sorted((sources.find(h), h) for h in SOURCE_BLOCKS if h in sources)
    return {h: sources[i:(starts[k + 1][0] if k + 1 < len(starts) else len(sources))].strip() for k, (i, h) in enumerate(starts)}


def entry_line(sources: str, source: str) -> str:
    """The whole SOURCES line of a playbook entry or step by its id, or "" when there is none."""
    source = source.strip()
    if not source or source in ("context", "knowledge", "offer", "crm", "client"):
        return ""
    for line in sources.splitlines():
        if line.strip().startswith(f"- {source} ·") or line.strip().startswith(f"{source} ·"):
            return line.strip().removeprefix("- ")
    return ""


def authorized_text(sources: str, card: dict) -> str:
    """The whole approved source a card rests on: its entry or step, the offer or the knowledge, and the entry or block
    where its quote is found. Facts are checked against this, not against the fragment the model copied."""
    blocks = source_blocks(sources)
    source = (card.get("source") or "").strip()
    quote = " ".join((card.get("source_quote") or "").split())
    parts = [blocks.get("OFFER (", "") if source == "offer" else blocks.get("COMPANY KNOWLEDGE (", "") if source == "knowledge"
             else blocks.get("CRM FIELDS OF THIS CONTACT (", "") if source == "crm"
             else blocks.get("THIS CLIENT, FROM THE PREPARATION (", "") if source == "client" else entry_line(sources, source)]
    if len(quote.split()) >= SOURCE_QUOTE_WORDS:
        for header, block in blocks.items():
            if header in LINE_BLOCKS:
                parts += [line.strip().removeprefix("- ") for line in block.splitlines() if brain.quote_in(quote, line)]
            elif brain.quote_in(quote, block):
                parts.append(block)
    return "\n".join(dict.fromkeys(part for part in parts if part))


def asserted(line: str) -> str:
    """The line without its questions: what it states."""
    line = re.sub(r"¿[^?]*\?", " ", line)
    return re.sub(r"[^.!]*\?", " ", line)


def offered(line: str) -> str:
    """What the line's questions offer to show about the product («¿te enseño cómo se rellenan solos?»): a claim."""
    found = re.findall(r"(?:enseñ|muestr|explic)\w*[^?¿]*?\b(c[oó]mo\s[^?]+)", " ".join(re.findall(r"¿([^?]*)\?", line)))
    return " / ".join(f.strip() for f in found)


# A card that starts with one of these is a note to the rep, not words to say: the playbook's guidance is written as
# instructions and a replay showed «…explorar qué pasa cuando la duda surge en directo…» on screen.
NOTE_VERBS = {"explorar", "preguntar", "entender", "cambiar", "profundizar", "confirmar", "proponer", "agradecer",
              "conseguir", "presentar", "aclarar", "responder", "contestar", "ofrecer", "investigar", "indagar", "mantener",
              "evitar", "escuchar", "dejar", "explore", "ask", "understand", "confirm", "propose", "clarify", "offer"}


def says_as_is(say: str) -> bool:
    """The card reads as words to say, not as a note about what to do: no clause starts with an instruction verb."""
    clauses = re.split(r"[,:;.]\s*", say.strip().lstrip("¿¡«\"'("))
    return not any(c.split(" ", 1)[0].lower() in NOTE_VERBS for c in clauses if c)


def basic_checks(card: dict, turns: list[dict], shown: list[dict], sources: str) -> Optional[str]:
    if not card["say"].strip():
        return "no_evidence"
    if len(card["say"].split()) < MIN_CARD_WORDS or not says_as_is(card["say"]):
        return "not_a_line"
    if len(card["say"].split()) > MAX_CARD_WORDS:
        return "too_long"
    quote = " ".join((card.get("source_quote") or "").split())
    card["authorized"] = authorized_text(sources, card)
    if (card["act"] == "answer" or quote) and not card["authorized"]:
        return "source_not_found"
    # A number an answer states that neither the call nor its approved source has; a number inside a question proposes.
    said = " ".join(t["text"] for t in turns) + " " + card["authorized"]
    if card["act"] == "answer" and brain.numbers_in(asserted(card["say"])) - brain.numbers_in(said):
        return "invented_number"
    if proposed_day(card["say"], " ".join(t["text"] for t in turns)):
        return "proposes_day"
    text = f"«{card['say']}»".lower()
    if any(SequenceMatcher(None, text, f"«{s['say']}»".lower()).ratio() > SAME_TEXT for s in shown):
        return "same_text_as_shown"
    return None


def after_goodbye(turns: list[dict], end: list[float], at: float) -> bool:
    """The other side said goodbye (a turn that ends with it) and has said nothing of substance since."""
    bye = None
    for i, t in enumerate(turns):
        if t["t"] > at:
            break
        tail = " ".join(t["text"].lower().split()[-GOODBYE_TAIL_WORDS:])
        if t["who"] == "them" and end[i] <= at and any(g in tail for g in GOODBYES):
            bye = i
    if bye is None:
        return False
    return not any(t["who"] == "them" and t["t"] <= at and substance(t["text"]) >= AFTER_GOODBYE_SUBSTANCE for t in turns[bye + 1:])


def rep_could_use(shown: list[dict], turns: list[dict], floors_them: list[tuple[float, float]], at: float) -> bool:
    """The rep has had the chance to use the card on screen: they closed it, said REP_WORDS words of substance since it
    appeared, or the other side began and finished a new intervention after it."""
    if not shown or not shown[-1].get("open", True):
        return True
    last = shown[-1]["visible_t"]
    return rep_said(turns, last, at) >= REP_WORDS or any(last < a and b <= at for a, b in floors_them)


def rests_on_their_words(out: dict, turns: list[dict]) -> bool:
    """The card names the words of theirs that make it the move now, copied from what they said. Before they have said
    anything there is nothing to rest on: the rep's own floor is the reason."""
    because = " ".join(str(out.get("because") or "").split())
    said = " ".join(t["text"] for t in turns if t["who"] == "them")
    if not said.strip():
        return True
    return len(because.split()) >= 3 and brain.quote_in(because, said)


# The rep pressed Responder: the same reading, told that help was asked for now. Silence stays possible, but a rep who asks
# wants the next move; the thread and the repeat check keep it from being the card already shown.
ASKED_NOTE = ("\n\nTHE REP ASKED YOU NOW («what do I say?»): give the next useful move from this conversation, an answer to "
              "what they just said or the next step toward the goal, not a move already made; silence only when nothing fits.")


# The sources are often in another language than the call (a Spanish playbook, a call in English). Told only "the language
# of the call", the model followed the sources: on an English test call 4 of 4 cards came out in Spanish, and with a
# general note still 2 of 4 when an approved answer matched (2026-12-09). Named, it follows.
LANGUAGE_NAMES = {"es": "Spanish", "en": "English", "fr": "French", "de": "German", "it": "Italian", "pt": "Portuguese", "ca": "Catalan"}
# Short words each language uses all the time and the others rarely: enough to tell which one the other side speaks.
FUNCTION_WORDS = {
    "es": {"que", "de", "el", "la", "los", "las", "es", "por", "para", "con", "una", "pero", "muy", "también", "está", "nosotros", "tenemos", "qué", "cómo", "ya"},
    "en": {"the", "and", "is", "are", "you", "we", "it", "of", "to", "what", "how", "that", "this", "with", "our", "have", "but", "do", "don't", "would"},
    "fr": {"le", "les", "et", "est", "vous", "nous", "pour", "avec", "une", "mais", "très", "c'est", "pas", "dans", "qui"},
    "de": {"der", "die", "das", "und", "ist", "wir", "sie", "nicht", "mit", "ein", "eine", "aber", "auch", "für", "wie"},
    "it": {"il", "che", "di", "è", "per", "con", "una", "ma", "molto", "anche", "sono", "non", "gli", "della", "come"},
    "pt": {"o", "os", "que", "de", "é", "para", "com", "uma", "mas", "muito", "também", "não", "nós", "você", "está"},
    "ca": {"que", "de", "el", "la", "és", "per", "amb", "una", "però", "molt", "també", "no", "nosaltres", "som", "està"},
}


def call_language(turns: list[dict]) -> Optional[str]:
    """The language the other side speaks, from their last words; None when it is not clear (too few words, or close)."""
    words = re.findall(r"[\w']+", " ".join(t["text"] for t in turns if t["who"] == "them")[-1500:].lower())
    hits = sorted(((sum(1 for w in words if w in vocab), code) for code, vocab in FUNCTION_WORDS.items()), reverse=True)
    (best, code), (second, _) = hits[0], hits[1]
    return code if best >= 4 and best >= 2 * second else None


def language_note(turns: list[dict]) -> str:
    name = LANGUAGE_NAMES.get(call_language(turns) or "")
    said = f"in {name}, the language the other side speaks" if name else "in the language the other side speaks in THE CONVERSATION"
    return (f"\n\nLANGUAGE: write both \"read\" and \"line\" {said}, even when these instructions, the SOURCES and their "
            "examples are in another language: translate what you take from them.")


ASKED_TRIES = 2  # more tries an asked reading gets after a dropped card; an automatic one gets one, only for a repeat


# ---------- the model ----------


_POOL: Optional[tuple[Any, httpx.AsyncClient]] = None


@asynccontextmanager
async def _kept_open():
    """The connections every reading and check share, kept open between requests (one pool per event loop)."""
    global _POOL
    loop = asyncio.get_running_loop()
    if _POOL is None or _POOL[0] is not loop or _POOL[1].is_closed:
        _POOL = (loop, httpx.AsyncClient(timeout=httpx.Timeout(TIMEOUT_S, connect=5.0), limits=httpx.Limits(
            max_connections=100, max_keepalive_connections=20, keepalive_expiry=KEEPALIVE_S)))
    yield _POOL[1]


async def _post(client: httpx.AsyncClient, url: str, headers: dict, payload: dict) -> str:
    resp = await client.post(url, headers=headers, json=payload)
    if resp.status_code >= 400:
        raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")
    content = ((resp.json().get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    if not content.strip():
        raise RuntimeError("empty answer")
    return content


async def ask(system: str, user: str, schema: dict, *, max_tokens: int, temperature: float,
              hedge_s: float = HEDGE_S) -> tuple[Optional[dict], dict]:
    """(parsed JSON or None, {"model", "latency_ms", "error"}): the direct provider with the tested model and a strict
    schema. Without an answer after `hedge_s` the same request goes to it a second time, and `ROUTER_AFTER_S` later to
    OpenRouter (the same model); the first answer wins. Every request so far failed: the next one starts at once."""
    meta: dict[str, Any] = {"model": None, "latency_ms": None, "error": None}
    effort = live_reasoning()["reasoning"]["effort"]
    base = {
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": temperature, "max_tokens": max_tokens,
        "response_format": {"type": "json_schema", "json_schema": {"name": "reading", "strict": True, "schema": schema}},
    }
    started = time.perf_counter()
    async with _kept_open() as client:
        # When each request starts, counted from the first: Together, Together again, then OpenRouter.
        plan: list[tuple[float, str, Callable[[], Any]]] = []
        direct = live_direct()
        if direct:
            url, key, _ = direct
            call = lambda: _post(client, url, {"Authorization": f"Bearer {key}"}, {**base, "model": CARD_MODEL, "reasoning_effort": effort})
            plan += [(0.0, f"direct:{CARD_MODEL}", call), (hedge_s, f"direct:{CARD_MODEL}", call)]
        router_key = (settings.OPENROUTER_API_KEY or "").strip()
        if router_key:
            model_r = (settings.COPILOT_MODEL or "").strip() or "deepseek/deepseek-v4.1-flash"
            headers = {"Authorization": f"Bearer {router_key}", "HTTP-Referer": settings.FRONTEND_URL, "X-Title": "Vocify Live Card"}
            plan.append((hedge_s + ROUTER_AFTER_S if plan else 0.0, f"openrouter:{model_r}", lambda: _post(
                client, OPENROUTER_URL, headers, {**base, "model": model_r, "reasoning": {"effort": effort}, **live_provider()})))
        if not plan:
            meta["error"] = "no model provider is configured"
            return None, meta
        running: dict[asyncio.Task, str] = {}
        errors: list[str] = []

        def start_next() -> None:
            _, name, call = plan.pop(0)
            running[asyncio.ensure_future(call())] = name

        start_next()
        try:
            while running:
                wait = max(0.0, plan[0][0] - (time.perf_counter() - started)) if plan else None
                done, _ = await asyncio.wait(running, timeout=wait, return_when=asyncio.FIRST_COMPLETED)
                if not done:
                    start_next()
                    continue
                for task in done:
                    name = running.pop(task)
                    try:
                        content = task.result()
                    except Exception as exc:
                        errors.append(f"{name}: {exc}")
                        continue
                    try:
                        parsed = json.loads(content)
                    except json.JSONDecodeError:
                        try:
                            parsed = extract_json(content)
                        except ValueError:
                            errors.append(f"{name}: not JSON")
                            continue
                    meta.update(model=name, latency_ms=int((time.perf_counter() - started) * 1000))
                    return (parsed if isinstance(parsed, dict) else None), meta
                if not running and plan:
                    start_next()
        finally:
            for task in running:
                task.cancel()
    meta.update(error="; ".join(errors) or "no answer", latency_ms=int((time.perf_counter() - started) * 1000))
    return None, meta


def also_approved(sources: str, cited: str) -> str:
    """The company's offer, knowledge and approved answers, without the part the card already cites."""
    blocks = source_blocks(sources)
    text = "\n\n".join(blocks[h] for h in ALSO_APPROVED_BLOCKS if blocks.get(h) and blocks[h] not in cited)
    return text[:ALSO_APPROVED_CHARS]


async def fact_check(card: dict, conversation: str, sources: str = "") -> tuple[Optional[dict], dict]:
    """A line states nothing the company's approved text or the conversation does not say."""
    source = card.get("authorized") or card.get("source_quote") or "(none: this line cites no approved source)"
    stated = " ".join(asserted(card["say"]).split()).strip(" .:;,")
    also = also_approved(sources, source)
    user = (f"SOURCE: «{source}»\n" + (f"ALSO APPROVED:\n{also}\n" if also else "")
            + f"THE CONVERSATION (latest last):\n{conversation or '-'}\nTHE LINE: «{card['say']}»\n"
            f"WHAT THE LINE STATES OUTSIDE ITS QUESTIONS: «{stated or '(nothing: only questions)'}»"
            + (f"\nWHAT ITS QUESTIONS OFFER TO SHOW THE PRODUCT DOING (a claim, judged like a statement): «{offered(card['say'])}»"
               if offered(card["say"]) else ""))
    return await ask(FACT_SYSTEM, user, FACT_SCHEMA, max_tokens=700, temperature=0.0, hedge_s=CHECK_HEDGE_S)


async def repeat_check(say: str, shown: list[dict], turns: list[dict], end: list[float], at: float) -> tuple[Optional[dict], dict]:
    """Whether the card adds a move: not one already shown (in other words or on another topic), not an echo of the
    latest turns, not what the seller just did. Asked of every card, the first one included (an echo needs no card before it)."""
    cards = "\n".join(f"- {int(s['visible_t'] // 60)}:{int(s['visible_t'] % 60):02d} «{s['say']}»" for s in shown)
    since = conversation_lines(turns, end, at, since=shown[-1]["visible_t"]) if shown else ""
    latest = conversation_lines(turns, end, at, n=REPEAT_TURNS)
    user = (f"CARDS ALREADY SHOWN:\n{cards or '(none)'}\nSAID SINCE THE LAST CARD:\n{since or '(nothing)'}\n"
            f"THE LATEST TURNS (latest last):\n{latest or '-'}\nTHE NEW CARD: «{say}»")
    return await ask(REPEAT_SYSTEM, user, REPEAT_SCHEMA, max_tokens=120, temperature=0.0, hedge_s=CHECK_HEDGE_S)


# ---------- one reading ----------


async def vet(out: dict, turns: list[dict], end: list[float], now: float, shown: list[dict], sources: str) -> tuple[dict, Optional[str], dict]:
    """The card the reading wrote, through the protections: (card, why it is dropped or None, what each check said)."""
    source = (out.get("source") or "").strip() or "context"
    quote = "" if source == "context" else (out.get("source_quote") or "")  # a line resting on the conversation quotes nothing
    line = (out.get("line") or "").strip()
    said = " ".join(t["text"] for t in turns)
    card = {"act": "answer" if source != "context" else "move", "say": fixed_days(line, sources, said), "source": source,
            "source_quote": quote}
    if card["say"] != line:
        card["days_fixed"] = line
    if card["act"] == "answer" and not authorized_text(sources, card):
        card["act"] = "move"
    why = basic_checks(card, turns, shown, sources)
    if why:
        return card, why, {}
    # No model check of the call closing: on 9-11 Nov 2026 its only 2 drops (of 359 cards) were wrong, both on the other
    # side putting the call off («Llámame la semana que viene… no quiero hablar ahora»), and it added nothing to the rep's
    # decisions. A card after their goodbye is still held back by after_goodbye.
    facts, repeat = await asyncio.gather(
        fact_check(card, conversation_lines(turns, end, now, n=FACT_TURNS, chars=FACT_CHARS), sources),
        repeat_check(card["say"], shown, turns, end, now),
    )
    checks = {"facts": facts[0], "repeat": repeat[0],
              "check_ms": max(m.get("latency_ms") or 0 for _, m in (facts, repeat))}
    if (facts[0] or {"unsupported": True})["unsupported"]:  # a check that did not answer lets nothing through
        return card, "unsupported_fact", checks
    if after_goodbye(turns, end, now):
        return card, "after_goodbye", checks
    if (repeat[0] or {}).get("repeats"):
        card["same_as"] = repeat[0].get("same_as", "")
        return card, "repeats", checks
    return card, None, checks


def _card_point(card: dict, call_id: str, turns: list[dict], now: float, labels: dict[str, str], responds: bool = False,
                visible_t: Optional[float] = None, read: Optional[str] = None, quote: Optional[str] = None) -> dict:
    """The card as a point of the shared state (shared/live-call/state.js): an approved answer is a "Respuesta", any
    other move a "Puedes preguntar" (kind deepen)."""
    them = [t for t in turns if t["who"] == "them"]
    # The island shows their words on the card's first line and drops a point without any: before they have spoken, the
    # latest words said.
    said = them[-1] if them else turns[-1]
    source = card["source"] if card["act"] == "answer" else None
    label = (labels.get(source) or labels.get(f"step:{source}")) if source else None
    entry = bool(source and source not in ("offer", "knowledge", "crm", "client") and label)
    return {
        "id": "card-" + hashlib.sha1(f"{call_id}|{now:.1f}|{card['say']}".encode()).hexdigest()[:12],
        "kind": "question" if source else "deepen",
        "tag_key": source if entry else "question",
        "tag": label.removeprefix("Playbook · ") if entry else None,
        "title": " ".join(said["text"].split()[-TITLE_WORDS:]),
        # A suggestion's interpretation: what just happened and where to go, shown above the words to say. None for an
        # answer. A window that does not know the field shows the card as before.
        "read": " ".join((read or "").split()) or None,
        # What an answer answers: their own words, as the reading copied them (the question they asked, the objection
        # they gave). Shown above the answer, on their side. None for a suggestion, or when the words are not theirs.
        "quote": " ".join((quote or "").split()).strip("«»\"“” ") or None,
        "turn_ids": [said["id"]],
        "said_at": round(now, 1),
        "decision": None, "decision_note": None,
        "answer": card["say"], "fallback": None, "gap": None,
        "source": {"id": source, "label": label or brain.GENERIC_SOURCES.get(source, source)} if source else None,
        "repeated": False, "outcome": "open",
        "visible_t": round(now if visible_t is None else visible_t, 1),
        # Sent back with the cards shown: what replaces this card, and when, depends on it.
        "responds": responds,
    }


async def read_card(body: Any, ctx: Any) -> dict:
    """One reading at a checkpoint: {"type": "result", "producer": "card", "points": [the card] or [], "closed": [the card
    it replaces], "event", "moment", "read_t", "trace"} (the points result's shape, so the renderer merges it the same way)."""
    turns = [{"id": t.id, "who": t.who, "name": t.name, "text": t.text, "t": t.t} for t in body.turns if t.text.strip()]
    result: dict[str, Any] = {"type": "result", "producer": "card", "state_version": body.state_version, "points": [], "closed": [],
                              "event": "", "moment": None, "read_t": None, "model": None, "latency_ms": None, "trace": {}}
    if not turns:
        result["event"] = "skipped:empty"
        return result
    end = ends(turns)
    # The latest turn lasts until now. Its words alone do not say when now is: a turn that kept growing (both voices on
    # one side for minutes) stopped the clock at 49.6 s, every card came out "at 49.6" and sorted above newer ones.
    if body.now_t is not None:
        end[-1] = max(end[-1], body.now_t)
    now = end[-1]
    shown = sorted(({"id": c.id, "say": c.say, "visible_t": c.visible_t, "open": c.open, "responds": c.responds} for c in body.cards),
                   key=lambda c: c["visible_t"])
    moment = due(body.reason, body.objection, turns, end, now, body.last_read_t)
    floors_them = them_floors(turns, end)
    # The card the rep has not had the chance to use yet: the reading says whether it stays, changes or goes. Asked for,
    # a new card takes the screen.
    pending = shown[-1] if moment not in (None, "asked") and shown and not rep_could_use(shown, turns, floors_them, now) else None
    result.update(moment=moment, read_t=round(now, 1))
    if moment is None:
        result["event"] = "skipped:not_a_moment"
        return result
    motion = (body.sales_motion_key or "").strip() or None
    sources = sources_text(ctx, motion)
    started = time.perf_counter()
    user = (reading_input(sources, turns, end, now, shown, pending) + (ASKED_NOTE if moment == "asked" else "")
            + (spotted(body.objection, ctx.snapshot) if moment == "them_urgent" else "") + language_note(turns))
    out, meta = await ask(SYSTEM, user, SCHEMA, max_tokens=TOKENS, temperature=READ_TEMPERATURE)
    trace: dict[str, Any] = {"reading": out, "reading_ms": meta["latency_ms"]}
    result.update(model=meta["model"], trace=trace)

    def finish(event: str) -> dict:
        result.update(event=event, latency_ms=int((time.perf_counter() - started) * 1000))
        return result

    if not out:
        result["error"] = meta["error"]
        return finish("error")
    status = (out.get("card_on_screen") or "no_card") if pending else "no_card"
    if pending and status == "no_card":  # a card on screen it did not account for: a new line replaces it
        status = "replace"
    trace["card_on_screen"] = status
    wrong = None
    if pending and status in ("invalid", "withdraw"):
        # Wrong now (it contradicts them, they answered it): off at once. Only no longer the best: not before it was read.
        if status == "withdraw" and now - pending["visible_t"] < MIN_READ_S:
            return finish("keep:card_on_screen_too_new")
        result["closed"] = [{"id": pending["id"], "outcome": "gone"}]
        if status == "withdraw" or out.get("decision") != "card" or not (out.get("line") or "").strip():
            return finish(status)
        # Wrong, and the same reading has the move for what they said instead: it is shown, not thrown away with the wrong
        # card, which the rep never used and so does not pace it (INDOTEL replay, 2026-12-01: «¿cuántos errores os aparecen en
        # ese mes de revisión?» after «dos personas un mes cada trimestre» was lost with the card it made wrong).
        wrong, pending = pending, None
    if pending and status == "keep":
        return finish("keep")
    if out.get("decision") != "card" or not (out.get("line") or "").strip():
        return finish("silence")
    if out.get("understanding_confidence") == "low":  # not sure what was meant (garbled, ambiguous, irony): no card
        return finish("low_confidence")
    # Whether "because" is found word for word in what they said is logged, no longer a reason to drop the card: a card
    # that reads between the lines rests on their words without quoting them, and the three cards this rule took off that
    # Dani saw (2026-11-14) were ones he wanted, one of them his favourite.
    trace["because_in_their_words"] = rests_on_their_words(out, turns)
    # The card responds to what they just raised, or is the reading's own initiative: only the second is paced. A response
    # is what the reading's own move says is one, what the turn check flagged, or what the rep asked for. A «¿no?» at the
    # end of their sentence is not enough to take the screen: it let a deeper question replace an answer 1.3 s after it
    # appeared (real meeting, 2026-11-11). It still opens the 30 s gap, as before.
    flagged = bool(body.objection and body.objection != "none")

    def responding(reading: dict) -> bool:
        return moment == "asked" or flagged or reading.get("kind") in RESPONDS

    responds = responding(out)
    paced = [c for c in shown if c is not wrong]
    if not pending and not (responds or moment == "them_urgent") and paced and now - paced[-1]["visible_t"] < MIN_GAP_S:
        return finish("drop:too_soon_after_last_card")
    if pending:
        # For the log: how old the card on screen is, what kind it is, and whether this client says which kind (a
        # dashboard loaded before 2026-11-11 does not).
        trace["on_screen"] = {"age_s": round(now - pending["visible_t"], 1), "responds": bool(pending.get("responds")),
                              "client_says_kind": any("responds" in c.model_fields_set for c in body.cards)}
    if pending:
        # A change: never once the rep has started to speak, nor before the card on screen could be read.
        if rep_said(turns, pending["visible_t"], now) >= 3:
            return finish("drop:rep_started_speaking")
        # A response is not kept waiting behind a card they have moved past (50 of the 226 cards dropped here in
        # production answered a flagged objection or question); the same card reworded ("update") waits like any other.
        if responds and status != "update":
            wait = MIN_SWAP_S if pending.get("responds") else 0.0
        else:
            wait = MIN_READ_S
        if now - pending["visible_t"] < wait:
            return finish("drop:card_on_screen_too_new")
    # An update keeps the intention of the card on screen: it is not checked as a repeat of it.
    against = [s for s in shown if s is not pending] if pending and status == "update" else shown
    card, why, checks = await vet(out, turns, end, now, against, sources)
    trace.update(card=card["say"], checks=checks)
    # Another try, told why: a day nobody said (any reading: one more try), or, when the rep asked, also the same move again, a
    # claim no source makes or the same words again (two more tries, each told every reason so far: a rep who pressed
    # Responder gets a move that stays inside what is written and is not one already made, rather than nothing).
    if why == "repeats" and moment != "asked":
        # Automatic: a card that adds nothing is silence. Another try cost ~2 s and its card came when the rep had moved on.
        trace["repeat_of"] = card.get("same_as", "")
        return finish("drop:repeats")
    tries = ASKED_TRIES if moment == "asked" else 1
    notes = ""
    while why and tries > 0:
        if why == "same_text_as_shown" and moment == "asked":
            # Asked again, the same words are the same move: the rep wants another one.
            text = f"«{card['say']}»".lower()
            card["same_as"] = max(shown, key=lambda c: SequenceMatcher(None, text, f"«{c['say']}»".lower()).ratio())["say"]
            why = "repeats"
        if why == "repeats":
            trace["repeat_of"] = card.get("same_as", "")
            notes += (f"\n\nYOUR CARD «{card['say']}» REPEATS «{card.get('same_as', '')}», already shown, with nothing new from them "
                      "since. Give a different next move that responds to what they said, or silence.")
        elif why == "proposes_day":
            notes += (f"\n\nYOUR CARD «{card['say']}» NAMES A DAY NOBODY SAID IN THE CALL. The rep agrees the day with them: "
                      "make the same move without naming a day (ask which day suits them), or silence.")
        # An automatic card that states what no source says is dropped, not rewritten. Rewritten, it was told to say «Eso te lo
        # confirmo con el equipo técnico»: a sentence of ours, not the company's, which came out as filler (8 of the 17 «te lo
        # confirmo» cards on Movertis calls, 2026-11-12, often to no question) and cost a second reading (~2 s).
        elif why == "unsupported_fact" and moment == "asked":
            what = ((checks.get("facts") or {}).get("what") or "").strip()
            notes += (f"\n\nYOUR CARD «{card['say']}» STATES WHAT NO SOURCE SAYS{f' ({what})' if what else ''}. Give a move that "
                      "claims nothing about the product beyond the SOURCES (a question about their situation, or a next step), or silence.")
        else:
            break
        tries -= 1
        retry, _ = await ask(SYSTEM, user + notes, SCHEMA, max_tokens=TOKENS, temperature=READ_TEMPERATURE)
        trace.setdefault("retries", []).append(retry)
        if not retry or retry.get("decision") != "card" or not (retry.get("line") or "").strip() or retry.get("understanding_confidence") == "low":
            return finish(f"drop:{why}→silence")
        out = retry
        card, why, checks = await vet(out, turns, end, now, against, sources)
        trace.update(card=card["say"], checks_retry=checks)
    if why:
        return finish(f"drop:{why}")
    replaces = pending["id"] if pending else None
    labels = brain.allowed_sources(ctx.snapshot, has_knowledge=bool(ctx.knowledge), has_offer=bool(ctx.product_context),
                                   has_history=bool(ctx.history), has_crm=bool(getattr(ctx, "crm", "")),
                                   has_client=bool(getattr(ctx, "client", "")))
    # The card appears when the reading ends, not when it was asked for: a reading of 4.1 s made its card look 4.1 s older
    # than it was to the next reading, and the 8 s it is given before another response replaces it were cut to 4.
    appears = now + (time.perf_counter() - started)
    result["points"] = [_card_point(card, body.call_id, turns, now, labels, responds=responding(out), visible_t=appears,
                                    read=out.get("read") if out.get("kind") != "answer" else None,
                                    quote=out.get("because") if out.get("kind") == "answer" and trace.get("because_in_their_words") else None)]
    # One card on screen: whatever was still open fades where it is ("gone"), replaced or not.
    result["closed"] = [{"id": s["id"], "outcome": "gone"} for s in shown if s.get("open", True) or s is wrong]
    trace["replaces"] = replaces or (wrong and wrong["id"])
    return finish(status if pending else "invalid:shown" if wrong else "shown")
