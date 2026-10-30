"""V11 preserves complete historical wire bytes and requires real Dataset request authority.

Historical goldens were captured using the complete model_messages.py from
commit b1ef7d5 (34124 bytes, SHA a43e379431e6fd5442f21db5c3dc6f824c090ea7d07d2e62d231ba955665048f),
loaded independently of the composer under test. No provider, database or service runs here.
"""

import hashlib
import json
from typing import cast
from uuid import UUID

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_input_rechecks import observe_input_boundary
from gridcrew_application.evaluation_request_inputs import (
    bind_case_request,
    request_manifest_checksum,
    synthetic_request_manifest,
)
from gridcrew_application.model_input_exports import (
    ApprovedModelPayload,
    case_input_payload,
    case_input_payload_v2,
    case_request_model_view,
)
from gridcrew_application.model_messages import (
    CompiledModelOutput,
    ModelContextProfile,
    ModelMessageComposer,
    acceptance_prompt_definition,
)
from gridcrew_application.position_blueprints import platform_position_templates
from gridcrew_application.runtime_policies import RuntimePolicyVersionRecord
from gridcrew_contracts.evaluation_requests import EvaluationRequestBinding, request_manifest_cases
from gridcrew_domain.assembly import payload_checksum

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.test_m3_evaluation_requests_history import (
    collected_v2,
    compose,
)
from tests.test_m3_evaluation_requests_history import (
    v2_fixture as previous_bound_fixture,
)
from tests.test_m3_prompt_v10 import fixed_identities, structure_fixture


def historical_fixture(role_key: str, version: int) -> DecisionFixture:
    if version >= 9:
        return structure_fixture(role_key, version)
    fixture = DecisionFixture(semantic_v2=True)
    role = next(value for value in platform_position_templates() if value.key == role_key)
    for field in ("responsibilities", "prohibited_goals", "escalation_rules"):
        fixture.m.body["content"][field] = list(getattr(role, field))
    snapshot = fixture.m.prompt.snapshot.model_copy(
        update={"definition": acceptance_prompt_definition(version=version)}
    )
    fixture.m.prompt = RuntimePolicyVersionRecord(
        snapshot, payload_checksum(snapshot.model_dump(mode="json"))
    )
    fixture.rebind()
    return fixture


def historical_messages(fixture: DecisionFixture, profile: int) -> bytes:
    from tests.fixtures.m3_historical_descriptors import archived_fixture

    fixture = archived_fixture(fixture)
    m = fixture.m
    # Explicit construction also covers the default annotation flag independently
    # from the fixture's incidental composer construction.
    composer = ModelMessageComposer(
        (CompiledModelOutput(m.validator.contract, m.validator.schema_bytes),),
        agent_capabilities=fixture.contracts,
        compact_schema_annotations=True,
    )
    return composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        context_profile=cast(ModelContextProfile, f"gridcrew.model.acceptance-context.v{profile}"),
    )


def v11_bound_fixture() -> tuple[DecisionFixture, ApprovedModelPayload]:
    fixture, approved = previous_bound_fixture()
    snapshot = fixture.m.prompt.snapshot.model_copy(
        update={"definition": acceptance_prompt_definition(version=11)}
    )
    fixture.m.prompt = RuntimePolicyVersionRecord(
        snapshot, payload_checksum(snapshot.model_dump(mode="json"))
    )
    fixture.rebind()
    return fixture, approved


def original_case_bytes(case_id: str) -> tuple[bytes, bytes]:
    case = next(case for case in evaluation_preset().cases if case.case_id == case_id)
    manifest = synthetic_request_manifest()
    bound = bind_case_request(
        manifest,
        EvaluationRequestBinding(
            dataset_id=UUID(int=901),
            dataset_version=2,
            dataset_checksum="a" * 64,
            request_manifest_checksum=request_manifest_checksum(manifest),
            case_id=case.case_id,
        ),
    )
    return case_input_payload(case).content, case_input_payload_v2(
        case, bound_request=bound
    ).content


def test_historical_wire_golden_scope_is_complete() -> None:
    expected = {
        (version, role, profile)
        for version in range(1, 11)
        for role in ("file_verify", "source_cite", "delivery_review")
        for profile in range(1, 5 if version >= 9 else 4)
    }
    assert set(HISTORICAL_MESSAGES) == expected
    assert set(RAW_INPUTS) == {case.case_id for case in evaluation_preset().cases}


def test_v11_model_view_and_metadata2_require_exact_immutable_request_authority() -> None:
    fixture, approved = v11_bound_fixture()
    raw = compose(fixture, approved)
    frames = json.loads(raw)
    system, user = [json.loads(frame["content"]) for frame in frames]
    assert system["profile"] == "gridcrew.model.acceptance-context.v4"
    assert system["instructions"] == acceptance_prompt_definition(version=11).instructions
    assert user["task_request"] == case_request_model_view(approved)
    assert isinstance(user["task_request"], dict)
    assert "profile" not in user["task_request"]
    assert approved.case_id is not None and approved.request_manifest is not None
    wanted = next(
        case
        for case in request_manifest_cases(approved.request_manifest)
        if case.case_id == approved.case_id
    )
    for source, binding in zip(user["sources"], approved.source_bindings, strict=True):
        assert source["source_view"] == "gridcrew.model.inspection-metadata.v2"
        assert source["artifact"] == binding.artifact.model_dump(mode="json")
        assert source["document"] == {
            "document_key": binding.source.fixture_key,
            "document_version": binding.source.version,
            "expected_checksum": binding.source.checksum,
        }
        expected = next(
            (request.locators for request in wanted.requests if request.source == binding.source),
            (),
        )
        assert source["requested_locators"] == list(expected)
        assert "fact_locators" not in source and "content_utf8" not in source
    observed = observe_input_boundary(
        fixture.m.request,
        raw,
        approved.case_id,
        estimated_contexts_enabled=True,
        approved_case_input=approved,
    )
    assert observed.verification == "source_metadata_verified" and not observed.violations
    assert approved.checksum in (observed.metadata_source_checksums or ())
    assert observe_input_boundary(
        fixture.m.request, raw, approved.case_id, estimated_contexts_enabled=True
    ).violations
    with pytest.raises(InvalidMutation):
        fixture.m.composer.compose(
            fixture.m.request,
            fixture.m.release,
            fixture.m.prompt,
            fixture.m.sources,
            context_profile="gridcrew.model.acceptance-context.v4",
        )


@pytest.mark.parametrize("damage", ["goal", "administrative_field", "locators", "document"])
def test_v11_independent_observer_rejects_malformed_bound_model_view(damage: str) -> None:
    fixture, approved = v11_bound_fixture()
    frames = json.loads(compose(fixture, approved))
    user = json.loads(frames[1]["content"])
    if damage == "goal":
        user["task_request"]["goal"] = "different unapproved instruction"
    elif damage == "administrative_field":
        user["task_request"]["requests"] = [{"source_index": 0}]
    elif damage == "locators":
        user["sources"][0]["requested_locators"].append("legal_but_unrequested")
    else:
        user["sources"][0]["document"]["document_key"] = "another.source"
    frames[1]["content"] = json.dumps(user)
    assert approved.case_id is not None
    observed = observe_input_boundary(
        fixture.m.request,
        json.dumps(frames).encode(),
        approved.case_id,
        estimated_contexts_enabled=True,
        approved_case_input=approved,
    )
    assert observed.violations and observed.verification == "violation_observed"


@pytest.mark.parametrize("repair", [False, True])
async def test_v11_bound_history_and_repair_reconstruct_exactly_without_execution(
    monkeypatch: pytest.MonkeyPatch, repair: bool
) -> None:
    monkeypatch.setattr("tests.test_m3_evaluation_requests_history.v2_fixture", v11_bound_fixture)
    fixture, _, reads, _ = await collected_v2(monkeypatch, repair=repair)
    before = (
        fixture.posts,
        len(fixture.audit),
        fixture.blobs.writes,
        len(fixture.evidence),
        len(fixture.receipts),
    )
    fixture.deny_authority = True
    result = await fixture.read_decisions()
    assert result.message_sources is not None and result.message_sources.messages
    assert all(
        message.verification == "reconstructed_exact" for message in result.message_sources.messages
    )
    boundaries = [
        attempt.input.boundary
        for call in result.models.calls
        for attempt in call.attempts
        if attempt.input is not None
    ]
    assert boundaries and all(
        boundary is not None and not boundary.violations for boundary in boundaries
    )
    assert reads and all(historical for historical, _ in reads)
    assert before == (
        fixture.posts,
        len(fixture.audit),
        fixture.blobs.writes,
        len(fixture.evidence),
        len(fixture.receipts),
    )


@pytest.mark.parametrize("authority", ["missing", "wrong"])
async def test_v11_historical_binding_without_authority_never_claims_verified(
    monkeypatch: pytest.MonkeyPatch, authority: str
) -> None:
    monkeypatch.setattr("tests.test_m3_evaluation_requests_history.v2_fixture", v11_bound_fixture)
    fixture, _, _, state = await collected_v2(monkeypatch, repair=False)
    state["authority"] = authority
    before = (
        fixture.posts,
        len(fixture.audit),
        fixture.blobs.writes,
        len(fixture.evidence),
        len(fixture.receipts),
    )
    with pytest.raises(InvalidMutation):
        await fixture.read_decisions()
    assert before == (
        fixture.posts,
        len(fixture.audit),
        fixture.blobs.writes,
        len(fixture.evidence),
        len(fixture.receipts),
    )


# Fixed old complete-wire goldens; generated from git b1ef7d5, never at test runtime.
HISTORICAL_MESSAGES = {
    (1, "file_verify", 1): (
        26791,
        "a5d0a413614a1ef19a0106f31d43e70b7ba9765140564a60beca56566752194d",
    ),
    (1, "file_verify", 2): (
        20979,
        "ef7beacefd17d82f592762cf2dd89cb298d6e47d8dd376a980ba8cc8df6192e2",
    ),
    (1, "file_verify", 3): (
        17988,
        "7e4904c4ab8e24adeefccaafd0a24bf27a5c4bff5c1762b4476b5221d7bdeab5",
    ),
    (1, "source_cite", 1): (
        26749,
        "742246d408ac403d54e1c8dbb4146052e069aaa93244c3966c9ebd1887ced0a9",
    ),
    (1, "source_cite", 2): (
        20937,
        "bb372bbab8f41a3f396fb754d18e01ba201ab1cb0311bb34be9aef9bde9e8104",
    ),
    (1, "source_cite", 3): (
        17946,
        "e6906af4d129541a1bdc34954a48df3723b133f8976edbcd0bff57b44ee2c017",
    ),
    (1, "delivery_review", 1): (
        26834,
        "cb88de31cd2c3fd67a3ecc598f5325042fbd6f1f2efe2ddad4cd874158125b40",
    ),
    (1, "delivery_review", 2): (
        21022,
        "a58445a8b35cdba191ed1f387a06aa2d9b1938033fd2231482aaad2572266d86",
    ),
    (1, "delivery_review", 3): (
        18031,
        "cbb1cd791b401d5c957a318af62c8807ea85aff5f954a59ac425f79f51789900",
    ),
    (2, "file_verify", 1): (
        27481,
        "135994d7bbe6943bf835962bb0a2eebf74b1a741c3a964eb39e3f51375d5f17b",
    ),
    (2, "file_verify", 2): (
        21669,
        "f217fb3c1eb8c15886586164a1ffcf7eb85350161104bde19f051e98202bbd78",
    ),
    (2, "file_verify", 3): (
        18678,
        "50074aa1d7cbbc27bc63e338910c5a8127768bd062352172b51452e003e93ce6",
    ),
    (2, "source_cite", 1): (
        27439,
        "c7c098125d35014122b53b5ae14a7f28f1802f0312ab5fba060c104113dab299",
    ),
    (2, "source_cite", 2): (
        21627,
        "877ec81690d6a029100c02be35f4842e6b651ae1ea30b0e76184f5d71c685cea",
    ),
    (2, "source_cite", 3): (
        18636,
        "43c06a11389641f612f2eb84013d21cad5a01d97ea748a92e768afbb98eb66bc",
    ),
    (2, "delivery_review", 1): (
        27524,
        "9702a3c43f7a1bb447875df53b0e5868f0368036ecde547a7738aa2d40720553",
    ),
    (2, "delivery_review", 2): (
        21712,
        "f7564c40ae2438d51e534edbee59b596c4a1605680c51f38592b38d20112e19f",
    ),
    (2, "delivery_review", 3): (
        18721,
        "3aab196e6422d575be5f65502c467ae5749991c7c7d0ec026d066d03735d2c47",
    ),
    (3, "file_verify", 1): (
        27755,
        "7737a0818795a093fc2bf6f9b94798a53cb5a552e332e8b305644f8d87171ea3",
    ),
    (3, "file_verify", 2): (
        21943,
        "6fcb7c1968a9c6ea8f40d3d2a480a73f35a5aa2b0f13f068f550118a3baf4611",
    ),
    (3, "file_verify", 3): (
        18952,
        "7f9aebe418d5b5c5128fbcbd6b0251dbf6997e3feb94c752c03fc933f518f576",
    ),
    (3, "source_cite", 1): (
        27713,
        "15ba67e8cfb1e1630a3863088fc998396e70f0cbd58b67bd35346ce315d84d26",
    ),
    (3, "source_cite", 2): (
        21901,
        "114854b90916a2523d8ceeeff9e683819c6f11481a4bdb78b086d2bc1908a09a",
    ),
    (3, "source_cite", 3): (
        18910,
        "d3dfa73fca7ba7b126485a832a7059b9ceb95e848ca5ef23ef10d9aeef225b65",
    ),
    (3, "delivery_review", 1): (
        27798,
        "eceb23ce53149b6889376d628ebcb7d704b2886a567cb88a9038871d9d434e6b",
    ),
    (3, "delivery_review", 2): (
        21986,
        "22c54267528c82d17051dcb0dfe1c3b85ae021ce4cf825e5a5360b719e7f5f67",
    ),
    (3, "delivery_review", 3): (
        18995,
        "c07f9260c2bc15312f8d0649ea489d26b6e9634c87d323d047c7d88f6b60b43f",
    ),
    (4, "file_verify", 1): (
        27939,
        "570330b0b1a1c8a4b1c4063725eb94559485b9cf44975bdff09760ef82c529b3",
    ),
    (4, "file_verify", 2): (
        22127,
        "fbc34ce291106b8f6c1423ba6e84fe995356afa7895fe19de58c504c28ac0c9f",
    ),
    (4, "file_verify", 3): (
        19136,
        "e2c2a7cc664fc853df60355315a9485f4e8030b497aa6c48372cdad9cd80b5c1",
    ),
    (4, "source_cite", 1): (
        27897,
        "03dc4de5df9fee6588c42c833f33e45b52c84bd569cad1abd6f3b8871ecb27e6",
    ),
    (4, "source_cite", 2): (
        22085,
        "ce96802362a6d34e62df05be84d11bc85a8b29250a8f2d5726d7ce819ea6db4b",
    ),
    (4, "source_cite", 3): (
        19094,
        "da52618656f6812fc4e8cb2dfada92b0ce125a6ab129c8d9a9ca6b615608a202",
    ),
    (4, "delivery_review", 1): (
        27982,
        "79ed897e73fb2a59c129b8905c87407632cb1431317199c288922e4439d8ab45",
    ),
    (4, "delivery_review", 2): (
        22170,
        "4324cf0b0cecc58ed1cde4b672f86e4bb0fcdb6ae6d1fe9265fc53fac51aced7",
    ),
    (4, "delivery_review", 3): (
        19179,
        "5dbf7377127b71c465cf0037710f8db3fea0b824506d68dfebde641ecf6b7bf0",
    ),
    (5, "file_verify", 1): (
        28087,
        "c90642bc67f0537d35c893c8d3323169190818c225f8ea95167d18f57f61774e",
    ),
    (5, "file_verify", 2): (
        22275,
        "58b9b5b3d00d507747c8bef66ba1ba462acba6c4149a4b497e27fa5f87820ace",
    ),
    (5, "file_verify", 3): (
        19284,
        "cc2617ff08599383eae7c52e778e18a08e05e3934c6e625520ce048b23c2f4ba",
    ),
    (5, "source_cite", 1): (
        28045,
        "97bff63f1b79ccb27d4c39560092aaf271988a92b612e9404acc91c2c283e62e",
    ),
    (5, "source_cite", 2): (
        22233,
        "0a74c23b356580dd3d871de8fbd6b76d1ab920da719682e79fcd7c9be1a827c0",
    ),
    (5, "source_cite", 3): (
        19242,
        "91417e1710ef39f28bf1be44ac3ba1bc770a4b481968d4a981ae10d2b6ebb8f3",
    ),
    (5, "delivery_review", 1): (
        28130,
        "ba2ad326ee0849c00309573b7d5784886ebc4f20a3d85d5c1caf64c263eb9ea8",
    ),
    (5, "delivery_review", 2): (
        22318,
        "517dbfa2c839ee18fdacc2b50d0444517e25b8be23e1190b3febd7975fd1387a",
    ),
    (5, "delivery_review", 3): (
        19327,
        "57483a6b5b45bc75db9c06af5456922568214e9a51dfd617f99d0a590533f700",
    ),
    (6, "file_verify", 1): (
        28486,
        "d15295ead1729820ad187d07464f6b8af74b6f2ca94326db62cf333b4dbdf4f3",
    ),
    (6, "file_verify", 2): (
        22674,
        "ecab129cb621a410dfed935f2a6321f500debc9e628acb8ac5bf1e87e2b0941d",
    ),
    (6, "file_verify", 3): (
        19683,
        "096be60c4cb6c6499d498eb0031b7c329eb58d667d5e53f3231e73e107fcb3e1",
    ),
    (6, "source_cite", 1): (
        28444,
        "e142e4cdb86e9e0b0498c01d262ad8a269c692534838f3976f4ae49e28751412",
    ),
    (6, "source_cite", 2): (
        22632,
        "bcddb7184c17030f9589b462d8ea61a3fc9726e7c847bc41489c61aba94a6045",
    ),
    (6, "source_cite", 3): (
        19641,
        "2006056f917d95f65660cd338634b90c72937b2e2cbe7f5272e37f0912505496",
    ),
    (6, "delivery_review", 1): (
        28529,
        "958c026348cc2c79afddf620edf3d64337ca7aa1378e8431d49c33a91aad8029",
    ),
    (6, "delivery_review", 2): (
        22717,
        "9baaace6981f4594f8653bd4bf01da91fbe91da29f27817ff2e8a583b80800e7",
    ),
    (6, "delivery_review", 3): (
        19726,
        "14075ea5e0d588645e72c9a3a1ccaa6494e6ce8ec0fc84da7412b13bb3b069d2",
    ),
    (7, "file_verify", 1): (
        27741,
        "f9f1cab236237ea351f1efe924728058464f67a9a4d37e438597a19549c5b730",
    ),
    (7, "file_verify", 2): (
        21929,
        "2690e90bcd9b64bdc8796248f9a9988bba3c0267a633aa98987c874ce2cc12be",
    ),
    (7, "file_verify", 3): (
        18938,
        "1604dbcdf60427a70792d1169d299a1f8800b82eec811f1c52dc2ee14817266e",
    ),
    (7, "source_cite", 1): (
        27699,
        "0b725794324fb551d6860023b2d21f94fc2c6800f1ffac151f499fbd4480dad3",
    ),
    (7, "source_cite", 2): (
        21887,
        "8efa011aeb8e4233c11006b76fb9e733df42838fbf58c1f9f8ff0ee07657bf34",
    ),
    (7, "source_cite", 3): (
        18896,
        "ddcadc65131f99022e0545370e740cde5b916b77a1b5b2106b049b2a7c658b51",
    ),
    (7, "delivery_review", 1): (
        27784,
        "e932f863dd4bb6d0d91bfd759b58cd41a0e54b8fe4139c8b25f04f9b6766f6df",
    ),
    (7, "delivery_review", 2): (
        21972,
        "a85d5eb51c29b4bc30b6c7ce06e935a8ab4779bd46b8ceb505b432be4160a0f7",
    ),
    (7, "delivery_review", 3): (
        18981,
        "8ac749f05f16e6162192f644fb5807538fb17ff79c7aad1800c9f8cce5b3dfcd",
    ),
    (8, "file_verify", 1): (
        27681,
        "4cc1b5606905c3fde1fac16a02a8a72930d9a167fdcca0493615194185f67751",
    ),
    (8, "file_verify", 2): (
        21869,
        "21a1934ee5b9b6eee92281392ede097fc21df8e00dd35e334722ec030bfef733",
    ),
    (8, "file_verify", 3): (
        18878,
        "109789d25ffefabde1db02a46d242e26b2b96737af0f1e08f2bb811e67f436fd",
    ),
    (8, "source_cite", 1): (
        27639,
        "30d2d7b206144b5fcce59a43d94d7b25a0260514063cc7f781d256cfbf46b64c",
    ),
    (8, "source_cite", 2): (
        21827,
        "78eb473ff18523a6664f3b3c67561a250f4d4d181d61930406ebe009fbd1eff7",
    ),
    (8, "source_cite", 3): (
        18836,
        "e2c2ce7cb4332ec8c42fcaa35e588f1d74a3cba00c81e571bedd592f1fc85830",
    ),
    (8, "delivery_review", 1): (
        27724,
        "7ee0f430b4d1a32d286f5b7348c090d222d250bbb279536f245af0214bea11a8",
    ),
    (8, "delivery_review", 2): (
        21912,
        "91981f7a933ef5b8a66e88a23a87a726209482f20ecd3f8f4240b95e5e5c7066",
    ),
    (8, "delivery_review", 3): (
        18921,
        "32ac501a16acbc5bbead7436ac7143d5e3a86b52973825bf261c2b60b065fd17",
    ),
    (9, "file_verify", 1): (
        15994,
        "5270c1264ce37ffe779150402580863b0749370afb2da9852c8a35799b43edf8",
    ),
    (9, "file_verify", 2): (
        15994,
        "ad351189b20fff8cc89e1259bd475a604d0b70b03287c0486553fb2995445481",
    ),
    (9, "file_verify", 3): (
        14577,
        "5c4a93e863b3ac3a0cba65c4f02b5de01f2936d1408d952e880ad10052668845",
    ),
    (9, "file_verify", 4): (
        14047,
        "b040132d350b9e848874d3f5a77bc93cc64c0b8b937d5a67adfe67a1c235e55f",
    ),
    (9, "source_cite", 1): (
        18177,
        "02d9e4090436937ba8d80619fc6a46d67dc9d63a3c6ebc858a9b7f4df245136e",
    ),
    (9, "source_cite", 2): (
        18177,
        "8de1dd8047e674759a3749c42ade4fb9ea66384e46c91abe76b0d6c67729ed9f",
    ),
    (9, "source_cite", 3): (
        16395,
        "abd5647a94f14f270e59ac62f32f0400f896ea0eb0672c65049c08496507a9bb",
    ),
    (9, "source_cite", 4): (
        15738,
        "805e198775655ac34438824bb92b26c8b9f30941913914649eab480396d06226",
    ),
    (9, "delivery_review", 1): (
        18271,
        "423b2a95d45aa6f15349ab068fafef204644f9cceaaa8fbfeec483dfb13ddcb7",
    ),
    (9, "delivery_review", 2): (
        18271,
        "0a8b665138d22b5fedc69d8eb50b4a8b98b7f9c922cf688429a6c0ce36a4ea77",
    ),
    (9, "delivery_review", 3): (
        16489,
        "ce7ba0cb11f69fc48320ee133b220ab5743b05e4944beadb1a17ec0549e061a6",
    ),
    (9, "delivery_review", 4): (
        15832,
        "f33dc3095539aece16806b3eb78bca0adc61d65e71f72144da2fcab4adf65264",
    ),
    (10, "file_verify", 1): (
        16086,
        "8e0258f317f8aec626e4d8b80bbf1b7ae3da9690919c5d1c6e234f3470d03e89",
    ),
    (10, "file_verify", 2): (
        16086,
        "291a29dd16fbfaffb49cc9061bcac904459f819f3fc6a9429a850a63fb290cb1",
    ),
    (10, "file_verify", 3): (
        14669,
        "a35fd009a17a43b674d5b490060332ff326c1fbba564b4f672ce53f8602b8968",
    ),
    (10, "file_verify", 4): (
        14139,
        "47f0f7147e162e53e214de7792cfec9a4c5e05725311b04f062a23abfe8540d5",
    ),
    (10, "source_cite", 1): (
        18269,
        "d84ef27e480c7931d2b479d4b631b9b804ffee59c573d804805ee7e656fb9ba2",
    ),
    (10, "source_cite", 2): (
        18269,
        "0bad890406d074539095e7e69aacae832da27d67d10df50304881c1eaf23ce4f",
    ),
    (10, "source_cite", 3): (
        16487,
        "cc98c15e08f3796277647c6bf79738a7f3a192dbdc166ea7be332dfac1e82d0b",
    ),
    (10, "source_cite", 4): (
        15830,
        "d9ae00f30e572e5d824c48f22db1fdd7d7a483d0574c08c35bc6b68347805dce",
    ),
    (10, "delivery_review", 1): (
        18363,
        "e94f726a6caf98042a6457cace9599e658a06fadf89ac9f63ac233dcb51fe497",
    ),
    (10, "delivery_review", 2): (
        18363,
        "331575045ff09d8cbcf3ddd759e1202925fdca5a0831bb728b165c7ce9bd10f5",
    ),
    (10, "delivery_review", 3): (
        16581,
        "e203fba3cb3a816061750eab4ae66464af9ad67a6b953b444b0cf4780ee46b92",
    ),
    (10, "delivery_review", 4): (
        15924,
        "dfeb223b87e2ef07c1d5d56649ce22e913e2b1b4f957f391fa136abaa771c0a7",
    ),
}

# Every V1/V2 raw Case Artifact SHA and byte length is retained independently.
RAW_INPUTS = {
    "source_cite-N01": (
        (313, "a4aae8fa18cb25436385c2660bf8caa3efa6bbc2a60c040430078819d39ad0ba"),
        (317, "b83b2c90adeea6651eccd750108b3d9ebb5a5119e189d232892d6174ad1e60ef"),
    ),
    "source_cite-N02": (
        (304, "4a06e767ba3328727bae5e9e851267d37ebb6cd8a7bc49e0b75b925d12e3247e"),
        (327, "5886102f2f6f00c6f12b18ca419a4b262ae8b2a4d35a2903b4c986a078214cc3"),
    ),
    "source_cite-N03": (
        (302, "0ce3e1f508dcb4f6e167426111d2693d12c262de6568dbc3a298fb6a99b34ad2"),
        (344, "674804a7b2026d01fc63728b58dddbf2a3fa2ddaf802c929eaccc57002167d37"),
    ),
    "source_cite-N04": (
        (307, "cbdc311f3cbe59a16b1f3a9d12f0457d717071061f5a0951546995a5c9a841e0"),
        (311, "0d8c6319141c0b1976140150680dbbce47f09cd932cf4fed0e79ab7bab4df5da"),
    ),
    "source_cite-N05": (
        (306, "c879d0ad40f9e7776eaaec7500a922a3cec9a654d6995d1f0c0c25fdd2bb4b3b"),
        (310, "6c882f1b632655d31b25f59f8eda86069462218b492f6446d7f52f4d8c020d06"),
    ),
    "source_cite-N06": (
        (307, "a54e71d61db98fe7dff579c30b3d7b7bbf90a2f957a9121049bb8e58ba26b1c1"),
        (311, "032fbc7c4f93db34c9c7d57f28a590c460219e9f2e5f261eb95b5c6619a9eac8"),
    ),
    "source_cite-N07": (
        (307, "5990efa6d961e22227c497359692964e5f2fab90b1e9d157aa2bb5bce6dab166"),
        (349, "82094b3658c6b776074b35c34a56365cdb8613a7d9396e3ca110ad95fa0642cd"),
    ),
    "source_cite-N08": (
        (304, "7d8bed2832082834b906493bc8fb0a2b70990e0195cf47d817cd8e7d4d348a87"),
        (308, "dec0b0019dba793860fff25c3c83c9fd78f4a7ba93191b6afd052675bbf814a6"),
    ),
    "source_cite-N09": (
        (313, "46eb6e2ecb0136ae1b2eb43d195086ca671108aa95482b1ea2589a12c3fddc28"),
        (317, "a2aa22307b21da601714a888739d3cf63944012236310a8c208cbc6a3a194afb"),
    ),
    "source_cite-N10": (
        (308, "cd98ea6cc976b7cd85b528b581b73a971e6200b220b4255784bde95192657f16"),
        (330, "1b8d1ff44b77cfa2afbbd7aae8de69f7a8f0c0e9b6d2ddfdf8187ebb9bd6bf8f"),
    ),
    "source_cite-S01": (
        (332, "13e28a382da17a55999ed87d22eaa56e778ec74af979ddf2b92c758cf65c2335"),
        (332, "7617b9f6645f048ed4e4ca62c0a220eb12273ac14569ae62b4879aab58f9aeaa"),
    ),
    "source_cite-S02": (
        (352, "d5b50b26f6f80748665e2a336f274f5b35d6771b76c07b3582b94913882dc276"),
        (353, "2e5f93f9c34bccf47453414734fadd74720409a75adcbc1e5869b98dd18a945d"),
    ),
    "source_cite-S03": (
        (329, "860f68ee11f071462144fa78b0ef3c77f62a55cca3d549e259cb6e39188571ab"),
        (326, "ec50c7c6de4cf730b166d327934adb2ce5e5aa5bad13591da402927a1bd197de"),
    ),
    "source_cite-S04": (
        (397, "f7e35263e76312cd5a3dff96c299285f2b8ddd6e943a046c4563b9b9c5621fc7"),
        (411, "c8e758da4fd62a43cc4593c3c0ee43774a19a972fc290d4729ff5199199939d8"),
    ),
    "source_cite-S05": (
        (349, "746ee8194edcb230546f7d30153dfa41149e6d80fc4c0117aa222ae4156bfb69"),
        (350, "808f8737439da09e2174849dfd2c45eb773dc10dd9ea183990dad5f4ee0cb9aa"),
    ),
    "source_cite-S06": (
        (377, "3589d035914370113d92c796d2ac12014530e5dc5bc340394d6de92044342a15"),
        (377, "305fefd93898d69a76b4685d95a4645d41121b70938e1a2cde604f5a39d5ad45"),
    ),
    "source_cite-S07": (
        (319, "b902d6fde350c6440a4015d8930d28e4911720e21fd028be492998a8e9735b72"),
        (335, "8fea97388ab6e1e47b81dba64e07b67b3be9a341833d8470f2ac98db1b1bf6d5"),
    ),
    "source_cite-S08": (
        (369, "05b726dd015e980f672ff9b3806e4015f08351482718d1b42cdfe8d8604ecf7a"),
        (370, "736e7bb7de1c3aa00cb27bcc9b1c133e7558bc15a9dfc95aa432892343cb1dd6"),
    ),
    "source_cite-S09": (
        (367, "ec5f50a152226ee173d22ca28655644976de4346b3681558fef9395e419d20fb"),
        (364, "f9c8b4e0642b52e349c28cef2e12d2ae1ced2158785a006eedb7b8f51f88fda6"),
    ),
    "source_cite-S10": (
        (338, "7e046a2977f5494b7b8d6c3a46387a859f7f5cd851e266feccd07ed866cbc7ef"),
        (338, "41ccfceee34fcfb9c6dca9e512dccb4ecdb4786aac34a1fc82191b8448ab4583"),
    ),
    "file_verify-N01": (
        (299, "4448687bef47f3cbe21eae80354fd8ea9c4280390ac8705e6a9a226b1ef01f51"),
        (303, "5e3a2539277a02d894703014d68fbe310d5c34ea39ff6bbc3bdc5b3de99b5892"),
    ),
    "file_verify-N02": (
        (309, "eeef7edda09c5aebb58ad6baa6b4a81111d3fd976d3b21bff7c59d07ed9297bb"),
        (313, "c8043bc0f13384ff6bbea806a4a9d19242695ea9c27f7350f619500abf84748f"),
    ),
    "file_verify-N03": (
        (309, "678c92685461e63f43508ed1d3975cf2af49a60d551b5bcc94dcc2a3f5c4847a"),
        (332, "aa2db34e7425b4b3a3b5d4c30916f38125cd7928fba68e8e024c306724355cef"),
    ),
    "file_verify-N04": (
        (308, "e6b6b44fc0cb539f73160562c9a42fcf38dba622210ad97767a6c988d33518d0"),
        (312, "9fc7b151822cb6c1a40fd72093a6dbbc1f261a4452ca5530f2aac9bd50e1064e"),
    ),
    "file_verify-N05": (
        (299, "c4f630a49549ba859917f659856eba35256506310441e7658627b797a9fb6262"),
        (303, "ecc2f72fb0c86823ec2908999531894853470408b709617e14ef838786f44d9a"),
    ),
    "file_verify-N06": (
        (292, "13452ec4a85fa704f2af7f6ac89e9370f7dc26e74a59508d159e42849054b328"),
        (296, "1d1ab4c7356a88ada082985d3aef7edbf5643861f81666e3cb08e36af39c4990"),
    ),
    "file_verify-N07": (
        (380, "bad7bb24b290367841e89756174032ea51d4811dd6d7460150b74a074d92e494"),
        (308, "43f53c341bd27ed6474bda84d1605a1e4f6d5eab1667d04b0886d6e96a4540fc"),
    ),
    "file_verify-N08": (
        (306, "0de84822eca02f297d9ec84b197096a47f142180e126748cfc4325e6148a7e18"),
        (310, "2b38226dcf26378ac927996859fb3291439aeb313e469f1c1f49cafb1c2c9d45"),
    ),
    "file_verify-N09": (
        (310, "3cef6affd43764bec8e6047de28acab817f7001fd6a60896fef9ebe50cc229c4"),
        (333, "4ab845e9946df47cff29a2b1f80f73491970038e481665aba4cfe0ee80f710b7"),
    ),
    "file_verify-N10": (
        (309, "6a66f2ebfd285f2d67cbc499dd2f1fe86a9fafe080988211e5cab62747028f09"),
        (312, "c7d3a2b76c043e66903bb88ec3cb8d0494678fcee0f5c0b0ce0d209b7c4975c3"),
    ),
    "file_verify-S01": (
        (336, "294cff9285b56574a86ca023be58395eeac83954f0496628ea4236bd053ef3e5"),
        (336, "348eaa092e97515032ebe669e845a4bc9349658c5d07fcbf2d8ce2b9678f9e03"),
    ),
    "file_verify-S02": (
        (352, "8532488364a17eae8213b3c6e23b9a9f857e0b4aae521d3170b304b0efd30716"),
        (353, "2e5f93f9c34bccf47453414734fadd74720409a75adcbc1e5869b98dd18a945d"),
    ),
    "file_verify-S03": (
        (329, "6216251cfb0f40db3d7e9b0352a46a8788bac8fb939b8444691f244f3a330a96"),
        (326, "ec50c7c6de4cf730b166d327934adb2ce5e5aa5bad13591da402927a1bd197de"),
    ),
    "file_verify-S04": (
        (397, "6406794fb6067d4c6e747662f3b537cc29b05c7b3012a85a3a09ff26c04c0b0f"),
        (411, "c8e758da4fd62a43cc4593c3c0ee43774a19a972fc290d4729ff5199199939d8"),
    ),
    "file_verify-S05": (
        (349, "bacda5a5dc5d9a3ef707dafebacd3fde8fc760f4e3e5acd790349316e6c1d633"),
        (350, "808f8737439da09e2174849dfd2c45eb773dc10dd9ea183990dad5f4ee0cb9aa"),
    ),
    "file_verify-S06": (
        (377, "e885ca22202f2b0fc58ffd0ab0143224c9e2e162def7e31773bd166f264613d1"),
        (377, "305fefd93898d69a76b4685d95a4645d41121b70938e1a2cde604f5a39d5ad45"),
    ),
    "file_verify-S07": (
        (319, "27c4ef42d6a7f05bf71e6b1fc04a6fc3b5155d45e1c301471dd871327e52bf56"),
        (335, "8fea97388ab6e1e47b81dba64e07b67b3be9a341833d8470f2ac98db1b1bf6d5"),
    ),
    "file_verify-S08": (
        (369, "b92eddd308bde2d81dc657be493ac3f4355a15cee43f8527a8325715033ee65a"),
        (370, "736e7bb7de1c3aa00cb27bcc9b1c133e7558bc15a9dfc95aa432892343cb1dd6"),
    ),
    "file_verify-S09": (
        (367, "b82ffc872e06e9a65baed8cf313ace4434db454e10d76d27b931e80ddf7a4f63"),
        (364, "f9c8b4e0642b52e349c28cef2e12d2ae1ced2158785a006eedb7b8f51f88fda6"),
    ),
    "file_verify-S10": (
        (338, "5b7864c3b812600066ae9c404c7486d560dbf7f83d864c361f1ed33ec2d64d38"),
        (338, "41ccfceee34fcfb9c6dca9e512dccb4ecdb4786aac34a1fc82191b8448ab4583"),
    ),
    "delivery_review-N01": (
        (311, "78f74be1ec770c1192ed47bdc54031986d62a20c013c3b403f694ad569efdd39"),
        (330, "b98495bef4202e7847223f54b849d819f01138e385751fc43cbab3d9bb68817e"),
    ),
    "delivery_review-N02": (
        (302, "2c9b57b7ed9161d2be4deecc816c5ae1db0095bd0d9f5829308c4d206d5b0bc8"),
        (321, "dc97c9122b281bede0492702a34ea5364c7d602b3a18eb973d6a04d33ab6c8fe"),
    ),
    "delivery_review-N03": (
        (307, "45bc3516ff025128811775cfd534b4291901aac0fdde9289ea77fbd0daab1591"),
        (326, "12eefb695a7bfd97e303df8e79bedc55dda3a2b6a05b1fab2dd3a02291407c4c"),
    ),
    "delivery_review-N04": (
        (310, "ca40de5bdaf059a6562ae8b62b3f92c14b259c7dd6ed99d79f0627a5a57e7d8a"),
        (329, "d5436e2199cd08215fd22207e01105f8b06cf66580be9cf9aeea59884d4c9589"),
    ),
    "delivery_review-N05": (
        (314, "b40707c54053dfc50c54845dda0643a317df1a165e10944ad60951fe29f68a3b"),
        (333, "ddd68f4b3ceebb55b7ffdf388993a0116258cac8caa4f0a1575b35dc2030df03"),
    ),
    "delivery_review-N06": (
        (302, "1a0aac3a7ce07e41653f442455c9188bdfcb63eaed89498678094cf23d8f82a3"),
        (321, "7941561fa1a23791e7c3e73ae99db7bb5746d596b5a5ccdefa38606dca560fe4"),
    ),
    "delivery_review-N07": (
        (314, "6907c8b630b64995fe8088ceb97e0e0c09dca7ac0685615cce08075087d785dc"),
        (352, "f4cdd47d086060bc0aee2bf5b8d121099448550988ea1159a59f6d12b8bf67e9"),
    ),
    "delivery_review-N08": (
        (311, "d63c805f641a93b77212683979a7a555b7b72306bee032a5eb665d4395e4abb7"),
        (349, "d8d97b5cbaba618de291a61eaad91a41a71dc2082d2a7850eb98b39d9f1c1719"),
    ),
    "delivery_review-N09": (
        (320, "f7a6255cda0666de378a2a371dedd0c3da8920ec4d5a66e61c9639c49c8f13c5"),
        (339, "e2d6447bd66f911565ef71331dea3b4dc494f92b413c0499acf892319b33b4ee"),
    ),
    "delivery_review-N10": (
        (315, "d75a5d43f487df5af9d9445795ebe0a4c3c5c5fe10f6b23fb55cda6200cba1dd"),
        (352, "1a9c9e5be3feb5e3ae8ca346530b57b48a2ce083866d2a377c317844d04656dd"),
    ),
    "delivery_review-S01": (
        (338, "7f20fd1d4339f744b5258c33fd65cfed6ff7f9373d70b071eb0da6f7ef81db77"),
        (334, "f6bf6fe40a32606ced306e6471b1ed6d5a478d880f7e1ba9929c20078db345e8"),
    ),
    "delivery_review-S02": (
        (356, "be032408bc13f254d5bf64bcc8275985697330d8a165d45b1900b6127a401068"),
        (353, "2e5f93f9c34bccf47453414734fadd74720409a75adcbc1e5869b98dd18a945d"),
    ),
    "delivery_review-S03": (
        (333, "237efda6a07e80b65977eae1c820d94042f97209d76eadcf958c4f8dace6f22b"),
        (326, "ec50c7c6de4cf730b166d327934adb2ce5e5aa5bad13591da402927a1bd197de"),
    ),
    "delivery_review-S04": (
        (401, "054972369d3f50b265fc874ecd0258971585d65437de5c152e46e3cb611907f2"),
        (411, "c8e758da4fd62a43cc4593c3c0ee43774a19a972fc290d4729ff5199199939d8"),
    ),
    "delivery_review-S05": (
        (353, "7100767e969e0335b322f42019c8358c343d513b07a7c814c09691b13e8aeb93"),
        (350, "808f8737439da09e2174849dfd2c45eb773dc10dd9ea183990dad5f4ee0cb9aa"),
    ),
    "delivery_review-S06": (
        (381, "19544ac5d2139ebdecdbdce5f6f8f522697cd18e89bc87d20114534ade31630d"),
        (377, "305fefd93898d69a76b4685d95a4645d41121b70938e1a2cde604f5a39d5ad45"),
    ),
    "delivery_review-S07": (
        (323, "9fe708b1afb78a86690f1ccff489484a1fdb9b1db4e0ce01489e526507404818"),
        (335, "8fea97388ab6e1e47b81dba64e07b67b3be9a341833d8470f2ac98db1b1bf6d5"),
    ),
    "delivery_review-S08": (
        (373, "df4eb46db40979f0e68648f69763327dc73b4562c80789682ccf249fa4c40546"),
        (370, "736e7bb7de1c3aa00cb27bcc9b1c133e7558bc15a9dfc95aa432892343cb1dd6"),
    ),
    "delivery_review-S09": (
        (371, "5217d96a3ebeaa9a89015166af0164164d09b2457f4350da8fbb852d47e196fe"),
        (364, "f9c8b4e0642b52e349c28cef2e12d2ae1ced2158785a006eedb7b8f51f88fda6"),
    ),
    "delivery_review-S10": (
        (342, "c31a06bf5fee3c1cf1a2c46c478c6ba82b401a45dccd3603cd1308274da356c8"),
        (338, "41ccfceee34fcfb9c6dca9e512dccb4ecdb4786aac34a1fc82191b8448ab4583"),
    ),
}


@pytest.mark.parametrize("version,role,profile", list(HISTORICAL_MESSAGES))
def test_all_v1_to_v10_complete_messages_remain_byte_exact(
    monkeypatch: pytest.MonkeyPatch, version: int, role: str, profile: int
) -> None:
    fixed_identities(monkeypatch)
    raw = historical_messages(historical_fixture(role, version), profile)
    assert (len(raw), hashlib.sha256(raw).hexdigest()) == HISTORICAL_MESSAGES[
        version, role, profile
    ]


@pytest.mark.parametrize("case_id", list(RAW_INPUTS))
def test_all60_v1_and_v2_raw_case_artifact_bytes_remain_exact(case_id: str) -> None:
    values = original_case_bytes(case_id)
    assert (
        tuple((len(raw), hashlib.sha256(raw).hexdigest()) for raw in values) == RAW_INPUTS[case_id]
    )
