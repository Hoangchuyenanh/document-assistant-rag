# Ethics and data policy

**Scope.** This document covers Goal 1 of my professional learning plan. It contains two
desk-based case analyses and the data-acceptance and source-recording rules the Document
Assistant enforces. Both cases are desk exercises. **No community, classmate or organisation
was consulted, and nothing here claims anyone's endorsement.** The prototype uses only the
sample study notes in `data/corpus.json`. They contain no personal information and no
culturally restricted material.

**Frameworks used**

| Framework | What I take from it for this project |
|---|---|
| ACS Code of Professional Ethics (2023): honesty, trustworthiness, respect | Be truthful about what the system can and cannot do; protect information entrusted to me; consider everyone affected, including their privacy and cultural values. |
| Privacy Act 1988 (Cth) and the Australian Privacy Principles | A benchmark for good practice on consent, purpose limitation, minimisation and disclosure. A student prototype may not be legally bound by the APPs, but I apply them as a standard. |
| AIATSIS Code of Ethics for Aboriginal and Torres Strait Islander Research (2020) | Four principles: Indigenous self-determination, Indigenous leadership, impact and value, sustainability and accountability. |
| Maiam nayri Wingara Indigenous Data Sovereignty principles | Aboriginal and Torres Strait Islander peoples' right to control the data ecosystem, and to data that is contextual, relevant, accountable and protective of individual and collective interests. |
| CARE Principles for Indigenous Data Governance | Collective benefit, Authority to control, Responsibility, Ethics. |

> Check the wording against the current published versions before you cite them in
> assessed work. Codes are revised (the ACS Code changed in 2023).

---

## Case 1: Personal documents in a study assistant

**Scenario.** To make the assistant "more useful", I consider adding a shared group-project
folder: meeting minutes naming my teammates, their student numbers and e-mail addresses,
peer-assessment comments, and a copy of my own academic transcript. In Gemini mode, retrieved
passages and the user's question are sent to an external API.

**Stakeholders.** My teammates (the data subjects: they agreed to group work, not to AI
processing). Me (developer and data custodian). Anyone given an API key to the assistant. UTS
(the institution whose processes generated the data). The LLM provider (a third party that
would receive passages).

**Ethical issues**

1. **Consent and purpose.** The data was shared for coursework coordination. Re-using it in
   an AI tool is a new purpose that my teammates never agreed to (purpose limitation, APP 6).
2. **Disclosure to a third party.** Gemini mode sends passages to an overseas provider. I
   cannot recall data once it is sent, and its retention follows the provider's terms, not mine.
3. **Exposure through answers.** Retrieval does not understand confidentiality. A question
   like "what feedback did the group get?" could surface a teammate's peer comments to anyone
   holding a key.
4. **Minimisation.** Names, numbers and marks are not needed to answer study questions about
   Git or testing, so collecting them adds risk with no benefit.
5. **Ownership is not authority.** The files are in *my* folder, but most of the personal
   information is about *other people*. Possessing data does not give me authority to
   repurpose it.

**Options considered**

| Option | Assessment |
|---|---|
| A. Add everything | Rejected: fails consent, minimisation and disclosure tests. |
| B. Redact or pseudonymise, then add | Possible, but redaction is error-prone and peer comments stay identifiable from context. The benefit is too small for the residual risk. |
| C. Ask every teammate for written consent and run in offline mode only | Ethically workable, but disproportionate for a study tool. Consent would also have to be revocable, which needs a deletion process I have not built. |
| **D. Use only my own, non-personal study notes** | **Chosen.** It meets the project's purpose with no personal data at all. |

**Decision and justification.** Option D. It is *honest*: the README states what data the
assistant holds and that it refuses when it lacks a source. It is *trustworthy*: no one else's
information is placed at risk. It is *respectful*: my teammates' reasonable expectations about
their data are kept.

**How the decision changes the design (enforced in code)**

- `contains_personal_info` must be `false` for every record, and the text is also scanned for
  e-mail addresses, Australian phone numbers and 8-digit student-number-like identifiers
  (`app/security.py::validate_corpus_record`). One failing record rejects the whole corpus.
- Logs store a SHA-256 fingerprint and the length of each question, never its text. E-mail
  addresses are masked in every log line (`app/main.py`, `app/security.py::redact`).
- The default mode is offline (`LLM_MODE=mock`), so no data leaves the machine unless Gemini
  mode is deliberately enabled. The README warns users not to put personal information in
  questions, because questions are sent to the provider in Gemini mode.

---

## Case 2: Hypothetical request to add restricted Indigenous cultural material

**Scenario (hypothetical).** Someone offers me digitised transcripts of recorded stories and
notes on ceremonial practice from an Aboriginal community collection, so that students "can
learn about culture" through the chatbot. Some items are marked as restricted, for example
to people of a particular gender or with particular cultural standing. The offer comes from
someone with access to a copy of the material, not from the community itself.

**Who has authority?** Not me. Not the person offering the copy. Not the university, and not
an archive acting alone. Authority sits with the **relevant community and its knowledge
holders**, exercised through the governance structures *the community itself* identifies.
Families have interests in recordings of their relatives, including protocols about deceased
persons. Under the Maiam nayri Wingara principles and CARE's *Authority to control*, the
community decides whether, how and by whom the material is used. A custodian holding a copy
does not change that.

**Risks if I proceeded without that authority**

1. **Irreversible disclosure.** Restricted knowledge could be shown to people not permitted
   to see it. In Gemini mode it would also leave my control. Neither harm can be undone.
2. **Decontextualisation and distortion.** Retrieval cuts passages out of context, and an
   LLM may paraphrase wrongly or hallucinate "cultural facts". That misrepresents the
   community and its knowledge.
3. **Loss of control over reuse.** Logs, caches and third-party processing could spread the
   material without attribution or any way to take it back. That conflicts with
   *Responsibility* and with *sustainability and accountability*.
4. **No benefit to the community.** The proposal serves students, not the community, which
   fails *impact and value* and *Collective benefit*.

**Decision.** Do not ingest the material. The prototype rejects any record whose
`cultural_protocol` is not `"none"`. It does so **even if authority were documented**,
because the system lacks the controls such material would need: role-based access, audit
trails, takedown and a community veto.

**What would be required before any use** (a consultation plan, not a claim that it happened)

1. **Authority:** identify the right community authority through the community's own
   processes, without assuming who speaks for whom.
2. **Purpose:** agree in writing what the material may be used for, and what it may not.
3. **Benefit:** co-design the project so the community benefits, under Indigenous leadership.
4. **Access:** define who can see which items, implement those restrictions technically, and
   keep the data on community-approved infrastructure, with no external LLM API unless the
   community agrees.
5. **Reuse and withdrawal:** attribute the material and respect Indigenous Cultural and
   Intellectual Property. Guarantee takedown and deletion on request, and give the community
   audit access.
6. **Review:** obtain human research ethics approval where the work counts as research
   involving Aboriginal and Torres Strait Islander peoples.

The public summary note `ethics-indigenous-data` in the corpus describes published principles
only. It contains no community knowledge, so it passes these rules.

---

## Data-acceptance rules (enforced at load time)

All rules are checked by `app/security.py::validate_corpus_record`, called from
`app/retriever.py::load_corpus`. Loading **fails closed**: any violation rejects the whole corpus.

| # | Rule | Rationale | Test |
|---|---|---|---|
| D1 | Every record declares `owner` and `licence` | Use only material I created or that is licensed for reuse | `test_corpus_policy_violations_are_rejected` |
| D2 | `contains_personal_info` must be `false` | Minimisation (Case 1) | same, plus `test_personal_data_in_text_is_rejected_even_if_flag_says_false` |
| D3 | The text must not contain e-mail addresses, AU phone numbers or 8-digit IDs | A second check in case the flag is set wrongly | `test_personal_data_in_text_is_rejected_even_if_flag_says_false` |
| D4 | `sensitivity` ∈ {`public`, `own-notes-nonsensitive`} | Allow-list rather than deny-list | `test_corpus_policy_violations_are_rejected` |
| D5 | `cultural_protocol` must be `"none"` | Community authority required, and the prototype lacks the controls (Case 2) | same |
| D6 | `source_id` is unique and matches `^[a-z0-9][a-z0-9-]{1,40}$` | Stable, citable identifiers | `test_duplicate_source_ids_are_rejected` |
| D7 | `added_on` is an ISO date; text is non-empty and ≤ 5,000 characters | Provenance and bounded inputs | `test_corpus_policy_violations_are_rejected` |
| D8 | One bad record rejects the whole load | Fail closed; never load a partially valid corpus silently | `test_one_bad_record_rejects_the_whole_corpus` |

**Checks a person must still do** (code cannot verify that metadata is *true*):

- [ ] I wrote this note myself, or its licence allows reuse, and the `licence` field says which.
- [ ] It names no individual other than public authors of published works.
- [ ] It contains no material that any community has placed under cultural protocols.
- [ ] Its purpose fits the assistant: study support for me.
- [ ] The change goes through a pull request so the metadata diff is reviewed.

## Source-recording rules (enforced at answer time)

| # | Rule | Where |
|---|---|---|
| S1 | Every passage carries its `source_id`, title and origin through retrieval to the response | `RetrievedPassage`, `AskResponse.sources` |
| S2 | An answer must cite at least one retrieved `source_id` and nothing else, or it is withheld (`ungrounded_model_output`) | `app/pipeline.py`, `check_citations` |
| S3 | If retrieval finds no passage above `MIN_RELEVANCE_SCORE`, the assistant refuses (`no_supporting_source`) instead of guessing | `app/pipeline.py`; regression DA-001 |
| S4 | `/sources` publishes each note's provenance metadata (not its text) so users can audit what the assistant knows | `app/main.py` |
| S5 | Each answer's log line records which `source_id`s were used, without the question text | `ask_completed` log event |

## Known limitations

- Metadata is self-declared, and the text scan only catches obvious patterns (not names or
  addresses).
- In Gemini mode the user's question goes to the provider. Users are warned, but the
  assistant cannot stop someone typing personal information.
- The citation check proves that an answer *points to* a retrieved source. It does not prove
  that the source *supports* every claim. Separate evaluation covers that (`eval/results.md`).
- Both cases are desk analyses written by one student. They need tutor or peer review, as
  planned in week 10 of the learning plan.
