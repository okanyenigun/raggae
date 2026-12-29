"""Metadata about texts as dictionaries, extracted by an LLM through hiyal's Extraction (stand-in and real), and added to chunks."""

import asyncio
import json
import subprocess
import sys
from types import SimpleNamespace
from typing import Any, Literal

import pytest
from pydantic import BaseModel, ValidationError

from raggae.documents.chunking import CharacterChunker, DocumentChunker
from raggae.documents.enrichment import (
    DocumentEnricher,
    DocumentEnrichment,
    Enricher,
    EnrichmentField,
    EnrichmentFindingCode,
    EnrichmentResult,
    LLMEnricher,
)
from raggae.llm import hiyal as adapter
from raggae.prompts import PromptHub
from tests.documents.chunking.conftest import LAMP, text, unified


class Unreadable(ValueError):
    """Stand-in for hiyal.models.StructuredOutputError."""


class ManyFailed(Exception):
    """Stand-in for hiyal.models.QueryManyError: a slot per text, None where it failed, and why."""

    def __init__(self, responses, errors):
        super().__init__("some texts failed")
        self.responses, self.errors = responses, errors


class FakeExtraction:
    """Stand-in for hiyal.utility.Extraction, with its contract: fields by alias, every text tried, then one error for all."""

    @staticmethod
    def extract_many(llm, system_prompt, texts, schema, *, max_concurrency):
        outcomes = []
        for one in texts:
            try:
                outcomes.append(FakeExtraction.extract(llm, system_prompt, one, schema))
            except Exception as error:
                outcomes.append(error)
        return FakeExtraction.collect(outcomes)

    @staticmethod
    async def extract_many_async(llm, system_prompt, texts, schema, *, max_concurrency):
        free = asyncio.Semaphore(max_concurrency)

        async def attempt(text):
            async with free:
                return await FakeExtraction.extract_async(llm, system_prompt, text, schema)

        return FakeExtraction.collect(await asyncio.gather(*map(attempt, texts), return_exceptions=True))

    @staticmethod
    def collect(outcomes):
        errors = {index: outcome for index, outcome in enumerate(outcomes) if isinstance(outcome, Exception)}
        if errors:
            raise ManyFailed([None if index in errors else SimpleNamespace(parsed=outcome) for index, outcome in enumerate(outcomes)], errors)
        return outcomes

    @staticmethod
    def extract(llm, system_prompt, text, schema):
        response = llm.query(system_prompt=system_prompt, user_prompt={"text": text, "schema": schema.model_json_schema()})
        return FakeExtraction.read(response, schema)

    @staticmethod
    async def extract_async(llm, system_prompt, text, schema):
        response = await llm.query_async(
            system_prompt=system_prompt, user_prompt={"text": text, "schema": schema.model_json_schema()}
        )
        return FakeExtraction.read(response, schema)

    @staticmethod
    def read(response, schema):
        if response.status != "completed":
            raise Unreadable("the answer is cut off")
        try:
            answer = json.loads(response.text)
        except json.JSONDecodeError as error:
            raise Unreadable(f"the answer is not JSON: {error}") from error
        names = {field.alias or name for name, field in schema.model_fields.items()}
        if not isinstance(answer, dict) or names - set(answer):
            raise Unreadable("the answer leaves out fields")
        try:
            return schema.model_validate(answer)
        except ValidationError as error:
            raise Unreadable(f"the answer does not fit: {error}") from error


class Model:
    """Stand-in hiyal client: answers each chunk with ``answer(chunk_text)``, recording every request."""

    def __init__(self, answer):
        self.answer = answer
        self.requests = []

    def query(self, system_prompt, user_prompt):
        self.requests.append((system_prompt, user_prompt))
        chunk = user_prompt["text"] if isinstance(user_prompt, dict) else user_prompt.text
        reply = self.answer(chunk)
        return reply if not isinstance(reply, str) else SimpleNamespace(status="completed", text=reply)


@pytest.fixture
def hiyal(monkeypatch):
    built = []

    def build(**settings):
        built.append(settings)
        return Model(lambda chunk: json.dumps({"keywords": ["lamp"]}))

    fake = SimpleNamespace(
        Extraction=FakeExtraction, LLM=build, built=built,
        QueryManyError=ManyFailed, StructuredOutputError=Unreadable, OutputSchema=lambda schema: None,
    )
    monkeypatch.setattr(adapter, "import_module", lambda name: fake)
    return fake


def chunks(size=50):
    """The three lamp sentences, cut into three chunks, or one with a large size."""
    return DocumentChunker(CharacterChunker(size=size, overlap=0)).chunk(unified(*LAMP))


def only(result):
    """The fields of a result about one chunk."""
    (values,) = result.fields.values()
    return values


def answers(**values):
    return lambda chunk: json.dumps(values)


def properties(model):
    return model.requests[0][1]["schema"]["properties"]


RISK = EnrichmentField(name="risk", prompt="How risky is the work this chunk describes?", type_=Literal["low", "medium", "high"])


def test_one_call_per_chunk_gives_the_chosen_presets_by_chunk_id_in_order(hiyal):
    source = chunks()
    model = Model(answers(keywords=["lamp", "battery"], summary="About the lamp."))
    result = DocumentEnricher(LLMEnricher(fields=("keywords", "summary"), llm=model)).enrich(source)
    assert list(result.fields) == [content.metadata.id_ for content in source.contents]
    assert list(result.fields.values()) == [{"keywords": ["lamp", "battery"], "summary": "About the lamp."}] * 3
    assert len(model.requests) == 3 and result.findings == ()
    assert model.requests[0][0] == PromptHub().get("enrich.system", "v1").text
    assert set(properties(model)) == {"keywords", "summary"}
    assert properties(model)["keywords"]["description"] == PromptHub().get("enrich.keywords", "v1").text


def test_every_preset_is_asked_for_by_default(hiyal):
    every = dict(
        keywords=["lamp"], tags=["Safety", "weather"], summary="Short.", questions=["When?"], entities=[], language="en",
        content_type="narrative",
    )
    model = Model(answers(**every))
    assert LLMEnricher(llm=model).enrich("The lamp works.") == every
    assert list(properties(model)) == list(LLMEnricher.PRESETS)


def test_the_callers_own_fields_go_with_presets_and_are_stored_as_validated(hiyal):
    class Part(BaseModel):
        name: str
        replaced: bool

    parts = EnrichmentField(name="parts", prompt="The lamp parts the chunk mentions.", type_=list[Part])
    notes = EnrichmentField(name="notes", prompt="Short notes.", type_=list[str])
    model = Model(answers(
        keywords=[" lamp ", "lamp"], risk="low", parts=[{"name": "cable", "replaced": True}], notes=[" as is ", " as is "],
    ))
    result = DocumentEnricher(LLMEnricher(fields=("keywords", RISK, parts, notes), llm=model)).enrich(chunks(4000))
    assert only(result) == {
        "keywords": ["lamp"], "risk": "low", "parts": [{"name": "cable", "replaced": True}], "notes": [" as is ", " as is "],
    }
    assert list(properties(model)) == ["keywords", "risk", "parts", "notes"]
    assert properties(model)["risk"]["description"] == RISK.prompt
    assert properties(model)["risk"]["enum"] == ["low", "medium", "high"]


def test_an_answer_outside_a_fields_type_is_a_finding(hiyal):
    result = DocumentEnricher(LLMEnricher(fields=(RISK,), llm=Model(answers(risk="extreme")))).enrich(chunks(4000))
    assert result.fields == {}
    assert [finding.code for finding in result.findings] == [EnrichmentFindingCode.FAILED]


def test_names_that_are_pydantic_attributes_still_work(hiyal):
    fields = tuple(EnrichmentField(name=name, prompt="Any word.", type_=str) for name in ("copy", "schema", "model_fields"))
    model = Model(answers(copy="a", schema="b", model_fields="c"))
    result = DocumentEnricher(LLMEnricher(fields=fields, llm=model)).enrich(chunks(4000))
    assert only(result) == {"copy": "a", "schema": "b", "model_fields": "c"}


def test_add_to_puts_the_fields_into_the_chunks_and_changes_nothing_else():
    source = chunks()
    result = DocumentEnricher(LengthEnricher()).enrich(source)
    contents = result.add_to(source.contents)
    assert [content.metadata.enrichment for content in contents] == [{"length": len(content.text)} for content in source.contents]
    bare = [content.model_copy(update={"metadata": content.metadata.model_copy(update={"enrichment": {}})}) for content in contents]
    assert bare == list(source.contents)
    # The chunks given are not changed.
    assert all(content.metadata.enrichment == {} for content in source.contents)


def test_results_can_be_added_one_after_another(hiyal):
    source = chunks()
    first = DocumentEnricher(LLMEnricher(fields=("keywords",), llm=Model(answers(keywords=["lamp"])))).enrich(source)
    second = DocumentEnricher(LLMEnricher(fields=("questions", RISK), llm=Model(answers(questions=["When?"], risk="high")))).enrich(source)
    contents = second.add_to(first.add_to(source.contents))
    assert contents[0].metadata.enrichment == {"keywords": ["lamp"], "questions": ["When?"], "risk": "high"}
    again = DocumentEnricher(LLMEnricher(fields=("keywords",), llm=Model(answers(keywords=["new"])))).enrich(source)
    assert again.add_to(contents)[0].metadata.enrichment == {"keywords": ["new"], "questions": ["When?"], "risk": "high"}


def test_fields_about_other_chunks_are_not_dropped_silently():
    source = chunks()
    result = DocumentEnricher(LengthEnricher()).enrich(source)
    with pytest.raises(ValueError, match="chunks that were not given"):
        result.add_to(source.contents[:1])
    assert EnrichmentResult().add_to(source.contents) == source.contents


def test_preset_answers_are_tidied(hiyal):
    model = Model(answers(
        keywords=["  solar lamp ", "", "battery", "solar lamp"],
        entities=[{"text": "Siemens", "kind": "organization"}, {"text": " Siemens ", "kind": "organization"}, {"text": " ", "kind": "other"}],
        summary="  Short.  ", language=" EN ", content_type="narrative",
    ))
    fields = ("keywords", "entities", "summary", "language", "content_type")
    enrichment = only(DocumentEnricher(LLMEnricher(fields=fields, llm=model)).enrich(chunks(4000)))
    assert enrichment == {
        "keywords": ["solar lamp", "battery"], "entities": [{"text": "Siemens", "kind": "organization"}],
        "summary": "Short.", "language": "en", "content_type": "narrative",
    }


def test_a_field_of_the_callers_own_limits_the_values(hiyal):
    tags = EnrichmentField(name="tags", prompt="Topics.", type_=list[Literal["maintenance", "safety"]])
    model = Model(answers(tags=["safety"]))
    enricher = LLMEnricher(fields=(tags,), llm=model)
    assert enricher.enrich(["The lamp works."]) == [{"tags": ["safety"]}]
    assert properties(model)["tags"]["items"]["enum"] == ["maintenance", "safety"]
    assert LLMEnricher(fields=(tags,), llm=Model(answers(tags=["weather"]))).enrich(["The lamp works."]) == [None]


@pytest.mark.parametrize("reply", [
    "Sorry, I cannot help with that.",
    json.dumps({"summary": "Only a summary."}),
    json.dumps({"keywords": "lamp, battery"}),
    SimpleNamespace(status="incomplete", text='{"keywords": ["la'),
])
def test_an_unreadable_answer_leaves_the_chunk_unset_with_a_finding(hiyal, reply):
    source = chunks()
    first = source.contents[0].text
    model = Model(lambda chunk: reply if chunk == first else json.dumps({"keywords": ["fine"]}))
    result = DocumentEnricher(LLMEnricher(fields=("keywords",), llm=model)).enrich(source)
    assert result.fields == {content.metadata.id_: {"keywords": ["fine"]} for content in source.contents[1:]}
    finding, = result.findings
    assert (finding.code, finding.content_id) == (EnrichmentFindingCode.FAILED, source.contents[0].metadata.id_)


def test_provider_errors_stop_the_run(hiyal):
    class Down:
        def query(self, system_prompt, user_prompt):
            raise ConnectionError("no network")

    with pytest.raises(ConnectionError):
        DocumentEnricher(LLMEnricher(fields=("keywords",), llm=Down())).enrich(chunks(4000))


def test_a_system_prompt_replaces_the_hubs_and_the_presets_keep_their_own(hiyal):
    model = Model(answers(keywords=["lamp"], risk="low"))
    LLMEnricher(fields=("keywords", RISK), system_prompt="Be brief.", llm=model).enrich("The lamp works.")
    assert model.requests[0][0] == "Be brief."
    assert properties(model)["keywords"]["description"] == PromptHub().get("enrich.keywords", "v1").text


def test_a_preset_is_a_ready_made_field_and_its_name_stands_for_it(hiyal):
    for name, field in LLMEnricher.PRESETS.items():
        assert isinstance(field, EnrichmentField) and field.name == name
        assert field.prompt == PromptHub().get(f"enrich.{name}", "v1").text
    keywords = LLMEnricher.PRESETS["keywords"]
    by_name, by_field, reworded = (Model(answers(keywords=[" lamp ", "lamp", ""])) for _ in range(3))
    assert LLMEnricher(fields=("keywords",), llm=by_name).enrich("The lamp works.") == {"keywords": ["lamp"]}
    assert LLMEnricher(fields=(keywords,), llm=by_field).enrich("The lamp works.") == {"keywords": ["lamp"]}
    assert by_name.requests == by_field.requests
    # A copy with another prompt keeps the preset's type, and so its tidying.
    copy = keywords.model_copy(update={"prompt": "Name three words."})
    assert LLMEnricher(fields=(copy,), llm=reworded).enrich("The lamp works.") == {"keywords": ["lamp"]}
    assert properties(reworded)["keywords"]["description"] == "Name three words."
    with pytest.raises(TypeError):
        LLMEnricher.PRESETS["keywords"] = copy  # type: ignore[index]


def test_a_field_named_as_a_preset_replaces_it(hiyal):
    keywords = EnrichmentField(name="keywords", prompt="Name three words.", type_=list[str])
    model = Model(answers(keywords=["lamp"], summary="Short."))
    assert LLMEnricher(fields=("summary", keywords), llm=model).enrich("The lamp works.") == {"summary": "Short.", "keywords": ["lamp"]}
    assert properties(model)["keywords"]["description"] == "Name three words."


def test_the_client_is_built_from_hiyal_settings(hiyal):
    DocumentEnricher(LLMEnricher(fields=("keywords",), provider="openai", model="gpt-5-mini", thinking_effort="low")).enrich(chunks(4000))
    assert hiyal.built == [{"provider": "openai", "model": "gpt-5-mini", "thinking_effort": "low"}]
    # An async client, for enrich_async, is built the same way.
    LLMEnricher(fields=("keywords",), provider="openai", asynchronous=True)
    assert hiyal.built[1] == {"provider": "openai", "asynchronous": True}


@pytest.mark.parametrize("arguments,error,message", [
    ({"fields": ()}, ValueError, "at least one"),
    ({"fields": "keywords"}, TypeError, "fields"),
    ({"fields": ("keywords", "colour")}, ValueError, "unknown preset 'colour'"),
    ({"fields": ("keywords", {"name": "risk"})}, TypeError, "EnrichmentFields"),
    ({"fields": ("keywords", "keywords")}, ValueError, "repeat"),
    ({"fields": ("risk", RISK)}, ValueError, "unknown preset"),
    ({"fields": ("tags", LLMEnricher.PRESETS["tags"])}, ValueError, "repeat"),
    ({"fields": ("tags", EnrichmentField(name="tags", prompt="Mine.", type_=str))}, ValueError, "repeat"),
    ({"fields": ("keywords",), "system_prompt": "  "}, ValueError, "blank"),
    ({"fields": ("keywords",), "system_prompt": 42}, TypeError, "system_prompt"),
    ({"fields": ("keywords",), "llm": Model(str), "max_concurrency": 0}, ValueError, "max_concurrency"),
    ({"fields": ("keywords",), "llm": Model(str), "max_concurrency": True}, TypeError, "max_concurrency"),
])
def test_bad_arguments_are_caller_errors(hiyal, arguments, error, message):
    with pytest.raises(error, match=message):
        LLMEnricher(**{"llm": Model(answers()), **arguments} if "provider" not in arguments else arguments)


@pytest.mark.parametrize("arguments,message", [
    ({"name": "risk level", "prompt": "p", "type_": str}, "pattern"),
    ({"name": "_risk", "prompt": "p", "type_": str}, "pattern"),
    ({"name": "risk", "prompt": "  ", "type_": str}, "blank"),
    ({"name": "risk", "prompt": "p", "type_": 42}, "type_ must be a type"),
    ({"name": "risk", "prompt": "p", "type_": "Undefined"}, "type_ must be a type"),
    ({"name": "risk", "prompt": "p"}, "type_"),
])
def test_a_bad_field_definition_is_rejected(arguments, message):
    with pytest.raises(ValidationError, match=message):
        EnrichmentField(**arguments)


def test_a_missing_hiyal_names_its_extra(monkeypatch):
    def missing(name):
        raise ImportError(name)

    monkeypatch.setattr(adapter, "import_module", missing)
    with pytest.raises(ImportError, match="llm-hiyal"):
        LLMEnricher(fields=("keywords",), llm=Model(answers()))


def test_only_a_chunking_result_is_enriched_and_the_result_round_trips(hiyal):
    enricher = LLMEnricher(fields=("keywords", RISK), llm=Model(answers(keywords=["lamp"], risk="low")))
    assert enricher.name == "enrichment_llm" and len(LLMEnricher.PRESETS) == 7
    with pytest.raises(TypeError, match="must be a ChunkingResult"):
        DocumentEnricher(enricher).enrich(unified(*LAMP))  # type: ignore[arg-type]
    result = DocumentEnricher(enricher).enrich(chunks())
    assert EnrichmentResult.model_validate_json(result.model_dump_json()) == result
    with pytest.raises(TypeError, match="must be a ChunkingResult"):
        DocumentEnricher(enricher).enrich(result)  # type: ignore[arg-type]


def test_contents_start_with_nothing_extracted():
    content = unified(text("One sentence.", "r1")).contents[0]
    assert content.metadata.enrichment == {}
    assert json.loads(content.model_dump_json())["metadata"]["enrichment"] == {}


def openai_answers(answer, asynchronous=False):
    """hiyal's own OpenAI client, the network replaced: each text is answered with ``answer(request)``, or that HTTP error status."""
    models, httpx = pytest.importorskip("hiyal.models"), pytest.importorskip("httpx")
    requests = []

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        reply = answer(json.dumps(body))
        if isinstance(reply, int):
            return httpx.Response(reply, json={"error": {"message": "refused", "type": "x", "code": "x", "param": None}})
        return httpx.Response(200, json={
            "id": "r", "object": "response", "created_at": 0, "model": "gpt-5-mini", "status": "completed",
            "parallel_tool_calls": False, "tool_choice": "auto", "tools": [],
            "output": [{
                "id": "m", "type": "message", "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": reply, "annotations": []}],
            }],
        })

    transport = httpx.MockTransport(respond)
    client = httpx.AsyncClient(transport=transport) if asynchronous else httpx.Client(transport=transport)
    llm = models.LLM(
        provider="openai", model="gpt-5-mini", api_key="none", max_retries=0, asynchronous=asynchronous, http_client=client
    )
    return llm, requests


def risk_or_nonsense(request):
    return "not JSON" if "lawn" in request else json.dumps({"keywords": ["lamp"], "risk": "low"})


FOUR = ["The lamp works.", "On the lawn.", "  ", "The panel is clean."]
LOW = {"keywords": ["lamp"], "risk": "low"}


def test_through_real_hiyal_the_schema_is_sent_and_an_unreadable_answer_is_none():
    llm, requests = openai_answers(risk_or_nonsense)
    enricher = LLMEnricher(fields=("keywords", RISK), llm=llm)
    assert enricher.enrich(FOUR) == [LOW, None, None, LOW]
    assert len(requests) == 3  # the blank text is not sent
    sent = requests[0]["text"]["format"]
    assert sent["type"] == "json_schema" and sent["schema"]["properties"]["risk"]["description"] == RISK.prompt
    assert PromptHub().get("enrich.system", "v1").text in json.dumps(requests[0], ensure_ascii=False)
    assert enricher.enrich("The lamp works.") == LOW
    with pytest.raises(ValueError, match="not JSON"):
        enricher.enrich("On the lawn.")
    assert enricher.enrich([]) == [] and enricher.enrich([" "]) == [None]


def test_through_real_hiyal_async_gives_the_same():
    async def main():
        llm, _ = openai_answers(risk_or_nonsense, asynchronous=True)
        enricher = LLMEnricher(fields=("keywords", RISK), llm=llm)
        return await enricher.enrich_async(FOUR), await enricher.enrich_async("The lamp works."), await enricher.enrich_async([])

    assert asyncio.run(main()) == ([LOW, None, None, LOW], LOW, [])


def test_through_real_hiyal_a_provider_error_is_raised_as_is():
    openai = pytest.importorskip("openai")
    llm, _ = openai_answers(lambda request: 401 if "panel" in request else risk_or_nonsense(request))
    with pytest.raises(openai.AuthenticationError):
        LLMEnricher(fields=("keywords", RISK), llm=llm).enrich(FOUR)


@pytest.mark.parametrize("type_", [dict[str, str], Any, list[dict[str, int]]])
def test_a_free_form_field_is_refused_when_the_enricher_is_built(type_):
    pytest.importorskip("hiyal.models")
    with pytest.raises(ValueError, match="facts is free-form"):
        LLMEnricher(fields=(EnrichmentField(name="facts", prompt="Facts.", type_=type_),), llm=Model(answers()))


def test_package_import_loads_no_hiyal():
    code = '''
import sys
from raggae.documents.enrichment import LLMEnricher
assert not any(name.split('.')[0] in ('hiyal', 'openai', 'anthropic') for name in sys.modules)
'''
    subprocess.run([sys.executable, "-c", code], check=True)


def test_the_worker_gives_a_dictionary_for_a_text_and_a_list_for_a_list(hiyal):
    enricher = LLMEnricher(fields=("keywords",), llm=Model(lambda chunk: json.dumps({"keywords": [chunk.split()[1]]})))
    assert enricher.enrich("The lamp works.") == {"keywords": ["lamp"]}
    # A blank text keeps its place; a form feed does not split a text.
    assert enricher.enrich(["The lamp works.", "  ", "The panel\fis clean."]) == [{"keywords": ["lamp"]}, None, {"keywords": ["panel"]}]
    assert enricher.enrich(("The lamp works.",)) == [{"keywords": ["lamp"]}]
    for wrong in (42, ["The lamp.", 42], b"bytes"):
        with pytest.raises(TypeError, match="a string, or a list or tuple of strings"):
            enricher.enrich(wrong)  # type: ignore[arg-type]


def test_an_unreadable_answer_is_none_in_a_list_and_an_error_alone(hiyal):
    enricher = LLMEnricher(fields=("keywords",), llm=Model(lambda chunk: "Sorry." if "lawn" in chunk else '{"keywords": []}'))
    assert enricher.enrich(["On the lawn.", "The lamp."]) == [None, {"keywords": []}]
    with pytest.raises(ValueError, match="not JSON"):
        enricher.enrich("On the lawn.")


class LengthEnricher:
    """An enricher without a model: any object with these three members works."""

    name = "length"

    def __init__(self, answer=lambda texts: [{"length": len(text)} for text in texts]):
        self.answer = answer

    def enrich(self, texts):
        return self.answer(texts)

    async def enrich_async(self, texts):
        return self.answer(texts)


def test_the_coordinator_takes_any_enricher():
    source = chunks()
    result = DocumentEnricher(LengthEnricher()).enrich(source)
    assert result.fields == {content.metadata.id_: {"length": len(content.text)} for content in source.contents}
    assert asyncio.run(DocumentEnricher(LengthEnricher()).enrich_async(source)) == result
    assert isinstance(LengthEnricher(), Enricher) and isinstance(DocumentEnricher(LengthEnricher()), DocumentEnrichment)


def test_a_chunk_without_an_answer_has_a_finding_and_keeps_its_earlier_fields():
    source = chunks(4000)
    earlier = DocumentEnricher(LengthEnricher()).enrich(source).add_to(source.contents)
    result = DocumentEnricher(LengthEnricher(lambda texts: [None] * len(texts))).enrich(source)
    assert result.fields == {} and result.add_to(earlier) == earlier
    finding, = result.findings
    assert (finding.code, finding.content_id) == (EnrichmentFindingCode.FAILED, source.contents[0].metadata.id_)
    assert "length" in finding.message


@pytest.mark.parametrize("answer,error,message", [
    (lambda texts: [], ValueError, "length returned 0 answers for 3 texts"),
    (lambda texts: {"length": 1}, TypeError, "length must return a list"),
    (lambda texts: [{"length": object()} for _ in texts], TypeError, "length must return a list"),
])
def test_an_enricher_that_breaks_its_contract_is_named(answer, error, message):
    with pytest.raises(error, match=message):
        DocumentEnricher(LengthEnricher(answer)).enrich(chunks())


def test_the_coordinator_needs_an_enricher():
    with pytest.raises(TypeError, match="LLMEnricher"):
        DocumentEnricher(object())  # type: ignore[arg-type]
