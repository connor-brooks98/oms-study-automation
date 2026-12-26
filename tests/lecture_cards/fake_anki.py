"""An Anki collection that decks can be added to, answering as AnkiConnect does."""

import base64
import json
import re

import httpx

from oms_hub.lecture_cards.anki_deck import NOTE_TYPE, DeckAnkiConnect


class DeckAnki:
    def __init__(self):
        self.calls = []
        self.closed = False
        self.drop_on = None  # (action, how many go through first)
        self.models = {NOTE_TYPE: ["Text", "Extra", "Lecture Notes", "ankihub_id"]}
        self.decks = {"Default"}
        self.notes = {}
        self.media = {}
        self.next_id = 1000

    def client(self):
        return DeckAnkiConnect(client=httpx.Client(transport=httpx.MockTransport(self.handle)))

    def handle(self, request):
        body = json.loads(request.content)
        action, params = body["action"], body["params"]
        if self.drop_on and self.drop_on[0] == action:
            if self.drop_on[1] == 0:
                self.closed = True
            self.drop_on = (action, self.drop_on[1] - 1)
        if self.closed:
            raise httpx.ConnectError("connection refused", request=request)
        self.calls.append((action, params))
        try:
            return httpx.Response(200, json={"result": self.answer(action, params), "error": None})
        except LookupError as error:
            return httpx.Response(200, json={"result": None, "error": str(error.args[0])})

    def add(self, text, *, extra="", tags=(), deck="AnKing Step Deck", cards=1):
        self.next_id += 10
        self.notes[self.next_id] = {
            "noteId": self.next_id,
            "modelName": "AnKingOverhaul",
            "fields": {"Text": {"value": text}, "Extra": {"value": extra}},
            "tags": list(tags),
            "cards": [self.next_id + number for number in range(1, cards + 1)],
            "deck": deck,
        }
        return self.next_id

    def answer(self, action, params):
        if action == "deckNames":
            return sorted(self.decks)
        if action == "getTags":
            return sorted({tag for note in self.notes.values() for tag in note["tags"]})
        if action == "modelNames":
            return list(self.models)
        if action == "modelFieldNames":
            return self.models[params["modelName"]]
        if action == "modelStyling":
            if params["modelName"] not in self.models:
                raise LookupError("model was not found")
            return {"css": ".cloze { color: blue; }"}
        if action == "createDeck":
            self.decks.add(params["deck"])
            return 1
        if action == "storeMediaFile":
            assert params["deleteExisting"] is False
            data, name = base64.b64decode(params["data"]), params["filename"]
            if self.media.get(name, data) != data:
                name = "renamed-" + name
            self.media[name] = data
            return name
        if action == "retrieveMediaFile":
            data = self.media.get(params["filename"])
            return base64.b64encode(data).decode() if data else False
        if action == "addNote":
            note = params["note"]
            assert note["deckName"] in self.decks and note["modelName"] in self.models
            text = note["fields"]["Text"]
            if any(old["fields"]["Text"]["value"] == text for old in self.notes.values()):
                raise LookupError("cannot create note because it is a duplicate")
            return self.add(
                text,
                extra=note["fields"]["Extra"],
                tags=note["tags"],
                deck=note["deckName"],
                cards=len(set(re.findall(r"\{\{c(\d)::", text))),
            )
        if action == "addTags":
            for note in params["notes"]:
                self.notes[note]["tags"].append(params["tags"])
            return None
        if action == "notesInfo":
            return [self.notes.get(note, {}) for note in params["notes"]]
        if action in {"findNotes", "findCards"}:
            kind, _, name = params["query"].strip('"').partition(":")
            if kind not in {"tag", "deck"}:
                return []
            name = name.replace("\\", "")
            found = [
                note
                for note in self.notes.values()
                if (name in note["tags"] if kind == "tag" else note["deck"] == name)
            ]
            if action == "findNotes":
                return [note["noteId"] for note in found]
            return [card for note in found for card in note["cards"]]
        if action == "sync":
            return None
        raise AssertionError(action)
