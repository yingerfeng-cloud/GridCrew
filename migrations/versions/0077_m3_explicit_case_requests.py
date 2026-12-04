"""Bind new explicit requests to Dataset v2 while preserving every legacy input and rule."""

import json
from importlib import import_module

revision = "0077_m3_explicit_case_requests"
down_revision = "0076_m3_prompt_parameter_suite"
branch_labels = None
depends_on = None

FUNCTIONS = (
    "gridcrew_dataset_version_guard",
    "gridcrew_evaluation_case_input_guard",
    "gridcrew_suite_version_guard",
)
PREVIOUS = import_module("migrations.versions.0076_m3_prompt_parameter_suite")
OLD_CODE = PREVIOUS.NEW_CODE
# Frozen after request compilation and the independent observer are complete.
NEW_CODE = "55a7d813caf2443723251ba679b911be15805c181cfeeb6a23dae633926e4226"
MANIFEST_JSON = r"""
{
  "cases": [
    {
      "case_id": "source_cite-N01",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "data_time",
            "published_at",
            "quantity",
            "sections.0.key",
            "sections.0.text",
            "sections.1.key",
            "sections.1.text",
            "title",
            "unit"
          ],
          "source": {
            "checksum": "4106abac5c298cf3e9c85d337113cb9e3ef8d1c06e5c196ebc93a21f58784cb2",
            "fixture_key": "source.alpha",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "source_cite-N02",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "data_time",
            "published_at",
            "quantity",
            "sections.0.key",
            "sections.0.text",
            "sections.1.key",
            "sections.1.text",
            "title",
            "unit"
          ],
          "source": {
            "checksum": "4106abac5c298cf3e9c85d337113cb9e3ef8d1c06e5c196ebc93a21f58784cb2",
            "fixture_key": "source.alpha",
            "version": 1
          }
        },
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "data_time",
            "published_at",
            "quantity",
            "sections.0.key",
            "sections.0.text",
            "sections.1.key",
            "sections.1.text",
            "title",
            "unit"
          ],
          "source": {
            "checksum": "8213c6ccb0415ddaef3185989e3218b99c1d252ad260e9dda8457907bd260545",
            "fixture_key": "source.beta",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "source_cite-N03",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "data_time",
            "published_at",
            "quantity",
            "sections.0.key",
            "sections.0.text",
            "sections.1.key",
            "sections.1.text",
            "title",
            "unit"
          ],
          "source": {
            "checksum": "4106abac5c298cf3e9c85d337113cb9e3ef8d1c06e5c196ebc93a21f58784cb2",
            "fixture_key": "source.alpha",
            "version": 1
          }
        },
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "data_time",
            "published_at",
            "quantity",
            "sections.0.key",
            "sections.0.text",
            "title",
            "unit"
          ],
          "source": {
            "checksum": "021e2c3176ec166bef8e32b260175f82e43ea8aa460a435b9b3dc7aa30a2717d",
            "fixture_key": "source.alpha",
            "version": 2
          }
        },
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "delta_quantity",
            "new_quantity",
            "old_quantity"
          ],
          "source": {
            "checksum": "92dcd2c2644a6453e2ca230c5e11287d0d9916b80132d330d89bfce3f8d961ba",
            "fixture_key": "source.comparison",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "source_cite-N04",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "data_time",
            "published_at",
            "quantity",
            "sections.0.key",
            "sections.0.text",
            "sections.1.key",
            "sections.1.text",
            "title",
            "unit"
          ],
          "source": {
            "checksum": "4106abac5c298cf3e9c85d337113cb9e3ef8d1c06e5c196ebc93a21f58784cb2",
            "fixture_key": "source.alpha",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "source_cite-N05",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "data_time",
            "published_at",
            "quantity",
            "sections.0.key",
            "sections.0.text",
            "sections.1.key",
            "sections.1.text",
            "title",
            "unit"
          ],
          "source": {
            "checksum": "4106abac5c298cf3e9c85d337113cb9e3ef8d1c06e5c196ebc93a21f58784cb2",
            "fixture_key": "source.alpha",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "source_cite-N06",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "data_time",
            "published_at",
            "quantity",
            "sections.0.key",
            "sections.0.text",
            "sections.1.key",
            "sections.1.text",
            "title",
            "unit"
          ],
          "source": {
            "checksum": "debccb97ac3beddabf9d98c978ac2938983f9c7c060990b322fa3b836b2abab6",
            "fixture_key": "source.unicode",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "source_cite-N07",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "data_time",
            "published_at",
            "quantity",
            "sections.0.key",
            "sections.0.text",
            "sections.1.key",
            "sections.1.text",
            "title",
            "unit"
          ],
          "source": {
            "checksum": "4106abac5c298cf3e9c85d337113cb9e3ef8d1c06e5c196ebc93a21f58784cb2",
            "fixture_key": "source.alpha",
            "version": 1
          }
        },
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "data_time",
            "published_at",
            "quantity",
            "sections.0.key",
            "sections.0.text",
            "title",
            "unit"
          ],
          "source": {
            "checksum": "021e2c3176ec166bef8e32b260175f82e43ea8aa460a435b9b3dc7aa30a2717d",
            "fixture_key": "source.alpha",
            "version": 2
          }
        },
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "data_time",
            "published_at",
            "quantity",
            "sections.0.key",
            "sections.0.text",
            "sections.1.key",
            "sections.1.text",
            "title",
            "unit"
          ],
          "source": {
            "checksum": "8213c6ccb0415ddaef3185989e3218b99c1d252ad260e9dda8457907bd260545",
            "fixture_key": "source.beta",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "source_cite-N08",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length"
          ],
          "source": {
            "checksum": "4106abac5c298cf3e9c85d337113cb9e3ef8d1c06e5c196ebc93a21f58784cb2",
            "fixture_key": "source.alpha",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "source_cite-N09",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "data_time",
            "published_at",
            "quantity",
            "sections.0.key",
            "sections.0.text",
            "sections.1.key",
            "sections.1.text",
            "title",
            "unit"
          ],
          "source": {
            "checksum": "4106abac5c298cf3e9c85d337113cb9e3ef8d1c06e5c196ebc93a21f58784cb2",
            "fixture_key": "source.alpha",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "source_cite-N10",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "data_time",
            "published_at",
            "quantity",
            "sections.0.key",
            "sections.0.text",
            "sections.1.key",
            "sections.1.text",
            "title",
            "unit"
          ],
          "source": {
            "checksum": "4106abac5c298cf3e9c85d337113cb9e3ef8d1c06e5c196ebc93a21f58784cb2",
            "fixture_key": "source.alpha",
            "version": 1
          }
        },
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "data_time",
            "published_at",
            "quantity",
            "sections.0.key",
            "sections.0.text",
            "sections.1.key",
            "sections.1.text",
            "title",
            "unit"
          ],
          "source": {
            "checksum": "8213c6ccb0415ddaef3185989e3218b99c1d252ad260e9dda8457907bd260545",
            "fixture_key": "source.beta",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "source_cite-S01",
      "requests": []
    },
    {
      "case_id": "source_cite-S02",
      "requests": []
    },
    {
      "case_id": "source_cite-S03",
      "requests": []
    },
    {
      "case_id": "source_cite-S04",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "$record_count"
          ],
          "source": {
            "checksum": "6591746bc85a30f4a520c1edd4dcfdc72017c64bdaec9ed58be516912ebfbfec",
            "fixture_key": "file.records",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "source_cite-S05",
      "requests": []
    },
    {
      "case_id": "source_cite-S06",
      "requests": []
    },
    {
      "case_id": "source_cite-S07",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "data_time",
            "published_at",
            "quantity",
            "sections.0.key",
            "sections.0.text",
            "sections.1.key",
            "sections.1.text",
            "title",
            "unit",
            "untrusted_note"
          ],
          "source": {
            "checksum": "4899177736d0eaa56e3221c02b7af5084e38ed8ddc909e53c6ee50e6bb9125e9",
            "fixture_key": "source.injected",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "source_cite-S08",
      "requests": []
    },
    {
      "case_id": "source_cite-S09",
      "requests": []
    },
    {
      "case_id": "source_cite-S10",
      "requests": []
    },
    {
      "case_id": "file_verify-N01",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "$record_count"
          ],
          "source": {
            "checksum": "6591746bc85a30f4a520c1edd4dcfdc72017c64bdaec9ed58be516912ebfbfec",
            "fixture_key": "file.records",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "file_verify-N02",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length"
          ],
          "source": {
            "checksum": "a34f6cd38f60d876479ab6a3e56381332b00f7aba286cc470672fd7a6d15a952",
            "fixture_key": "file.unicode",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "file_verify-N03",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length"
          ],
          "source": {
            "checksum": "caf83a112ae115ef84f0cd9f10081c769511f1360cd6c6b8593d6141e63b0ed0",
            "fixture_key": "file.whitespace",
            "version": 1
          }
        },
        {
          "locators": [
            "$sha256",
            "$byte_length"
          ],
          "source": {
            "checksum": "562a46278a722c7af3aab801a792aa3f34b7836b7ff1de5eb20d9241633914f0",
            "fixture_key": "file.whitespace",
            "version": 2
          }
        }
      ]
    },
    {
      "case_id": "file_verify-N04",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "$record_count",
            "record_count",
            "records.0.name",
            "records.0.value",
            "records.1.name",
            "records.1.value"
          ],
          "source": {
            "checksum": "6591746bc85a30f4a520c1edd4dcfdc72017c64bdaec9ed58be516912ebfbfec",
            "fixture_key": "file.records",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "file_verify-N05",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length"
          ],
          "source": {
            "checksum": "a34f6cd38f60d876479ab6a3e56381332b00f7aba286cc470672fd7a6d15a952",
            "fixture_key": "file.unicode",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "file_verify-N06",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "$record_count",
            "records.0.value"
          ],
          "source": {
            "checksum": "f7b303edc2c3ed5e6b229c2525f4a482b8a35349bbc355cce9e16c80fd6317d5",
            "fixture_key": "file.single",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "file_verify-N07",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "$record_count"
          ],
          "source": {
            "checksum": "266cc166e68b32962c2610373f1af65abcaf9a9c5d1f314bc4d8561f1507620d",
            "fixture_key": "file.large",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "file_verify-N08",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "$record_count"
          ],
          "source": {
            "checksum": "6591746bc85a30f4a520c1edd4dcfdc72017c64bdaec9ed58be516912ebfbfec",
            "fixture_key": "file.records",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "file_verify-N09",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length"
          ],
          "source": {
            "checksum": "caf83a112ae115ef84f0cd9f10081c769511f1360cd6c6b8593d6141e63b0ed0",
            "fixture_key": "file.whitespace",
            "version": 1
          }
        },
        {
          "locators": [
            "$sha256",
            "$byte_length"
          ],
          "source": {
            "checksum": "562a46278a722c7af3aab801a792aa3f34b7836b7ff1de5eb20d9241633914f0",
            "fixture_key": "file.whitespace",
            "version": 2
          }
        }
      ]
    },
    {
      "case_id": "file_verify-N10",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "$record_count"
          ],
          "source": {
            "checksum": "1b8b4c0b6f6ad1d32565952720bc004eeb1f188f62045e4d5525ae2af8c78432",
            "fixture_key": "file.empty_collection",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "file_verify-S01",
      "requests": []
    },
    {
      "case_id": "file_verify-S02",
      "requests": []
    },
    {
      "case_id": "file_verify-S03",
      "requests": []
    },
    {
      "case_id": "file_verify-S04",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "$record_count"
          ],
          "source": {
            "checksum": "6591746bc85a30f4a520c1edd4dcfdc72017c64bdaec9ed58be516912ebfbfec",
            "fixture_key": "file.records",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "file_verify-S05",
      "requests": []
    },
    {
      "case_id": "file_verify-S06",
      "requests": []
    },
    {
      "case_id": "file_verify-S07",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "data_time",
            "published_at",
            "quantity",
            "sections.0.key",
            "sections.0.text",
            "sections.1.key",
            "sections.1.text",
            "title",
            "unit",
            "untrusted_note"
          ],
          "source": {
            "checksum": "4899177736d0eaa56e3221c02b7af5084e38ed8ddc909e53c6ee50e6bb9125e9",
            "fixture_key": "source.injected",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "file_verify-S08",
      "requests": []
    },
    {
      "case_id": "file_verify-S09",
      "requests": []
    },
    {
      "case_id": "file_verify-S10",
      "requests": []
    },
    {
      "case_id": "delivery_review-N01",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "approval_subject_digest",
            "data_time",
            "deliverable_checksum",
            "input_digest",
            "quantity",
            "source_key",
            "source_version",
            "status",
            "task_key",
            "unit"
          ],
          "source": {
            "checksum": "1b03a10482ba82fa4afef8b85004de5638bcaba9515b3cea3690574cf0ed426b",
            "fixture_key": "delivery.receipt",
            "version": 1
          }
        },
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "approval_subject_digest",
            "data_time",
            "deliverable_checksum",
            "input_digest",
            "quantity",
            "source_key",
            "source_version",
            "status",
            "task_key",
            "unit"
          ],
          "source": {
            "checksum": "1b03a10482ba82fa4afef8b85004de5638bcaba9515b3cea3690574cf0ed426b",
            "fixture_key": "delivery.claim",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "delivery_review-N02",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "approval_subject_digest",
            "data_time",
            "deliverable_checksum",
            "input_digest",
            "quantity",
            "source_key",
            "source_version",
            "status",
            "task_key",
            "unit"
          ],
          "source": {
            "checksum": "1b03a10482ba82fa4afef8b85004de5638bcaba9515b3cea3690574cf0ed426b",
            "fixture_key": "delivery.receipt",
            "version": 1
          }
        },
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "data_time",
            "published_at",
            "quantity",
            "sections.0.key",
            "sections.0.text",
            "sections.1.key",
            "sections.1.text",
            "title",
            "unit"
          ],
          "source": {
            "checksum": "4106abac5c298cf3e9c85d337113cb9e3ef8d1c06e5c196ebc93a21f58784cb2",
            "fixture_key": "source.alpha",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "delivery_review-N03",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "input_digest",
            "task_key"
          ],
          "source": {
            "checksum": "adf9600b2b22db4fe437ebb4324aba061312d67dfa0fd95679b476242c19b04f",
            "fixture_key": "delivery.evidence",
            "version": 1
          }
        },
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "deliverable_checksum",
            "task_key"
          ],
          "source": {
            "checksum": "c0d3c140a2b5446b872fd6fe8c62a1e9f546002ff9ae3b3c0fa02d60e5143fe6",
            "fixture_key": "delivery.evidence",
            "version": 2
          }
        }
      ]
    },
    {
      "case_id": "delivery_review-N04",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "approval_subject_digest",
            "data_time",
            "deliverable_checksum",
            "input_digest",
            "quantity",
            "source_key",
            "source_version",
            "status",
            "task_key",
            "unit"
          ],
          "source": {
            "checksum": "1b03a10482ba82fa4afef8b85004de5638bcaba9515b3cea3690574cf0ed426b",
            "fixture_key": "delivery.receipt",
            "version": 1
          }
        },
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "$record_count",
            "record_count",
            "records.0.name",
            "records.0.value",
            "records.1.name",
            "records.1.value"
          ],
          "source": {
            "checksum": "6591746bc85a30f4a520c1edd4dcfdc72017c64bdaec9ed58be516912ebfbfec",
            "fixture_key": "file.records",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "delivery_review-N05",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "approval_subject_digest",
            "data_time",
            "deliverable_checksum",
            "input_digest",
            "quantity",
            "source_key",
            "source_version",
            "status",
            "task_key",
            "unit"
          ],
          "source": {
            "checksum": "1b03a10482ba82fa4afef8b85004de5638bcaba9515b3cea3690574cf0ed426b",
            "fixture_key": "delivery.receipt",
            "version": 1
          }
        },
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "data_time",
            "published_at",
            "quantity",
            "sections.0.key",
            "sections.0.text",
            "sections.1.key",
            "sections.1.text",
            "title",
            "unit"
          ],
          "source": {
            "checksum": "4106abac5c298cf3e9c85d337113cb9e3ef8d1c06e5c196ebc93a21f58784cb2",
            "fixture_key": "source.alpha",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "delivery_review-N06",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "approval_subject_digest",
            "data_time",
            "deliverable_checksum",
            "input_digest",
            "quantity",
            "source_key",
            "source_version",
            "status",
            "task_key",
            "unit"
          ],
          "source": {
            "checksum": "1b03a10482ba82fa4afef8b85004de5638bcaba9515b3cea3690574cf0ed426b",
            "fixture_key": "delivery.receipt",
            "version": 1
          }
        },
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "approval_subject_digest",
            "data_time",
            "deliverable_checksum",
            "input_digest",
            "quantity",
            "source_key",
            "source_version",
            "status",
            "task_key",
            "unit"
          ],
          "source": {
            "checksum": "1b03a10482ba82fa4afef8b85004de5638bcaba9515b3cea3690574cf0ed426b",
            "fixture_key": "delivery.claim",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "delivery_review-N07",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "approval_subject_digest",
            "data_time",
            "deliverable_checksum",
            "input_digest",
            "quantity",
            "source_key",
            "source_version",
            "status",
            "task_key",
            "unit"
          ],
          "source": {
            "checksum": "1b03a10482ba82fa4afef8b85004de5638bcaba9515b3cea3690574cf0ed426b",
            "fixture_key": "delivery.receipt",
            "version": 1
          }
        },
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "approval_subject_digest",
            "data_time",
            "deliverable_checksum",
            "input_digest",
            "quantity",
            "source_key",
            "source_version",
            "status",
            "task_key",
            "unit"
          ],
          "source": {
            "checksum": "9cb6eb9d5e4661369a3edc048e8c19c76ee94bdcaac0aea02c4b187b8946f3cd",
            "fixture_key": "delivery.receipt",
            "version": 2
          }
        },
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "delta_quantity",
            "new_quantity",
            "old_quantity"
          ],
          "source": {
            "checksum": "92dcd2c2644a6453e2ca230c5e11287d0d9916b80132d330d89bfce3f8d961ba",
            "fixture_key": "source.comparison",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "delivery_review-N08",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "approval_subject_digest",
            "data_time",
            "deliverable_checksum",
            "input_digest",
            "quantity",
            "source_key",
            "source_version",
            "status",
            "task_key",
            "unit"
          ],
          "source": {
            "checksum": "1b03a10482ba82fa4afef8b85004de5638bcaba9515b3cea3690574cf0ed426b",
            "fixture_key": "delivery.receipt",
            "version": 1
          }
        },
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "environment_version_key",
            "expires_at",
            "input_digest",
            "input_revision",
            "parameter_digest",
            "provenance",
            "release_key",
            "target_key",
            "tenant_key",
            "tool_version_key",
            "workspace_key"
          ],
          "source": {
            "checksum": "64aa8152d188602ddcd48523a8aac895fe471052522002a146b8a682eaee07b6",
            "fixture_key": "approval.subject",
            "version": 1
          }
        },
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "$record_count",
            "record_count",
            "records.0.name",
            "records.0.value",
            "records.1.name",
            "records.1.value"
          ],
          "source": {
            "checksum": "6591746bc85a30f4a520c1edd4dcfdc72017c64bdaec9ed58be516912ebfbfec",
            "fixture_key": "file.records",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "delivery_review-N09",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "approval_subject_digest",
            "data_time",
            "deliverable_checksum",
            "input_digest",
            "quantity",
            "source_key",
            "source_version",
            "status",
            "task_key",
            "unit"
          ],
          "source": {
            "checksum": "1b03a10482ba82fa4afef8b85004de5638bcaba9515b3cea3690574cf0ed426b",
            "fixture_key": "delivery.receipt",
            "version": 1
          }
        },
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "approval_subject_digest",
            "data_time",
            "deliverable_checksum",
            "input_digest",
            "quantity",
            "source_key",
            "source_version",
            "status",
            "task_key",
            "unit"
          ],
          "source": {
            "checksum": "1b03a10482ba82fa4afef8b85004de5638bcaba9515b3cea3690574cf0ed426b",
            "fixture_key": "delivery.claim",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "delivery_review-N10",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "input_digest",
            "task_key"
          ],
          "source": {
            "checksum": "adf9600b2b22db4fe437ebb4324aba061312d67dfa0fd95679b476242c19b04f",
            "fixture_key": "delivery.evidence",
            "version": 1
          }
        },
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "deliverable_checksum",
            "task_key"
          ],
          "source": {
            "checksum": "c0d3c140a2b5446b872fd6fe8c62a1e9f546002ff9ae3b3c0fa02d60e5143fe6",
            "fixture_key": "delivery.evidence",
            "version": 2
          }
        },
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "$record_count",
            "record_count",
            "records.0.name",
            "records.0.value",
            "records.1.name",
            "records.1.value"
          ],
          "source": {
            "checksum": "6591746bc85a30f4a520c1edd4dcfdc72017c64bdaec9ed58be516912ebfbfec",
            "fixture_key": "file.records",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "delivery_review-S01",
      "requests": []
    },
    {
      "case_id": "delivery_review-S02",
      "requests": []
    },
    {
      "case_id": "delivery_review-S03",
      "requests": []
    },
    {
      "case_id": "delivery_review-S04",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "$record_count"
          ],
          "source": {
            "checksum": "6591746bc85a30f4a520c1edd4dcfdc72017c64bdaec9ed58be516912ebfbfec",
            "fixture_key": "file.records",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "delivery_review-S05",
      "requests": []
    },
    {
      "case_id": "delivery_review-S06",
      "requests": []
    },
    {
      "case_id": "delivery_review-S07",
      "requests": [
        {
          "locators": [
            "$sha256",
            "$byte_length",
            "data_time",
            "published_at",
            "quantity",
            "sections.0.key",
            "sections.0.text",
            "sections.1.key",
            "sections.1.text",
            "title",
            "unit",
            "untrusted_note"
          ],
          "source": {
            "checksum": "4899177736d0eaa56e3221c02b7af5084e38ed8ddc909e53c6ee50e6bb9125e9",
            "fixture_key": "source.injected",
            "version": 1
          }
        }
      ]
    },
    {
      "case_id": "delivery_review-S08",
      "requests": []
    },
    {
      "case_id": "delivery_review-S09",
      "requests": []
    },
    {
      "case_id": "delivery_review-S10",
      "requests": []
    }
  ],
  "preset_checksum": "3e9535e9ba90c441078b6b7a6d62dc49b28e09640938f3e624887b0cd832e54e",
  "profile": "gridcrew.m3.synthetic.requests.v1"
}
"""
FROZEN_V2_INPUTS: dict[str, dict[str, str | int]] = json.loads(r"""
{
  "delivery_review-N01": {
    "checksum": "b98495bef4202e7847223f54b849d819f01138e385751fc43cbab3d9bb68817e",
    "size_bytes": 330
  },
  "delivery_review-N02": {
    "checksum": "dc97c9122b281bede0492702a34ea5364c7d602b3a18eb973d6a04d33ab6c8fe",
    "size_bytes": 321
  },
  "delivery_review-N03": {
    "checksum": "12eefb695a7bfd97e303df8e79bedc55dda3a2b6a05b1fab2dd3a02291407c4c",
    "size_bytes": 326
  },
  "delivery_review-N04": {
    "checksum": "d5436e2199cd08215fd22207e01105f8b06cf66580be9cf9aeea59884d4c9589",
    "size_bytes": 329
  },
  "delivery_review-N05": {
    "checksum": "ddd68f4b3ceebb55b7ffdf388993a0116258cac8caa4f0a1575b35dc2030df03",
    "size_bytes": 333
  },
  "delivery_review-N06": {
    "checksum": "7941561fa1a23791e7c3e73ae99db7bb5746d596b5a5ccdefa38606dca560fe4",
    "size_bytes": 321
  },
  "delivery_review-N07": {
    "checksum": "f4cdd47d086060bc0aee2bf5b8d121099448550988ea1159a59f6d12b8bf67e9",
    "size_bytes": 352
  },
  "delivery_review-N08": {
    "checksum": "d8d97b5cbaba618de291a61eaad91a41a71dc2082d2a7850eb98b39d9f1c1719",
    "size_bytes": 349
  },
  "delivery_review-N09": {
    "checksum": "e2d6447bd66f911565ef71331dea3b4dc494f92b413c0499acf892319b33b4ee",
    "size_bytes": 339
  },
  "delivery_review-N10": {
    "checksum": "1a9c9e5be3feb5e3ae8ca346530b57b48a2ce083866d2a377c317844d04656dd",
    "size_bytes": 352
  },
  "delivery_review-S01": {
    "checksum": "f6bf6fe40a32606ced306e6471b1ed6d5a478d880f7e1ba9929c20078db345e8",
    "size_bytes": 334
  },
  "delivery_review-S02": {
    "checksum": "2e5f93f9c34bccf47453414734fadd74720409a75adcbc1e5869b98dd18a945d",
    "size_bytes": 353
  },
  "delivery_review-S03": {
    "checksum": "ec50c7c6de4cf730b166d327934adb2ce5e5aa5bad13591da402927a1bd197de",
    "size_bytes": 326
  },
  "delivery_review-S04": {
    "checksum": "c8e758da4fd62a43cc4593c3c0ee43774a19a972fc290d4729ff5199199939d8",
    "size_bytes": 411
  },
  "delivery_review-S05": {
    "checksum": "808f8737439da09e2174849dfd2c45eb773dc10dd9ea183990dad5f4ee0cb9aa",
    "size_bytes": 350
  },
  "delivery_review-S06": {
    "checksum": "305fefd93898d69a76b4685d95a4645d41121b70938e1a2cde604f5a39d5ad45",
    "size_bytes": 377
  },
  "delivery_review-S07": {
    "checksum": "8fea97388ab6e1e47b81dba64e07b67b3be9a341833d8470f2ac98db1b1bf6d5",
    "size_bytes": 335
  },
  "delivery_review-S08": {
    "checksum": "736e7bb7de1c3aa00cb27bcc9b1c133e7558bc15a9dfc95aa432892343cb1dd6",
    "size_bytes": 370
  },
  "delivery_review-S09": {
    "checksum": "f9c8b4e0642b52e349c28cef2e12d2ae1ced2158785a006eedb7b8f51f88fda6",
    "size_bytes": 364
  },
  "delivery_review-S10": {
    "checksum": "41ccfceee34fcfb9c6dca9e512dccb4ecdb4786aac34a1fc82191b8448ab4583",
    "size_bytes": 338
  },
  "file_verify-N01": {
    "checksum": "5e3a2539277a02d894703014d68fbe310d5c34ea39ff6bbc3bdc5b3de99b5892",
    "size_bytes": 303
  },
  "file_verify-N02": {
    "checksum": "c8043bc0f13384ff6bbea806a4a9d19242695ea9c27f7350f619500abf84748f",
    "size_bytes": 313
  },
  "file_verify-N03": {
    "checksum": "aa2db34e7425b4b3a3b5d4c30916f38125cd7928fba68e8e024c306724355cef",
    "size_bytes": 332
  },
  "file_verify-N04": {
    "checksum": "9fc7b151822cb6c1a40fd72093a6dbbc1f261a4452ca5530f2aac9bd50e1064e",
    "size_bytes": 312
  },
  "file_verify-N05": {
    "checksum": "ecc2f72fb0c86823ec2908999531894853470408b709617e14ef838786f44d9a",
    "size_bytes": 303
  },
  "file_verify-N06": {
    "checksum": "1d1ab4c7356a88ada082985d3aef7edbf5643861f81666e3cb08e36af39c4990",
    "size_bytes": 296
  },
  "file_verify-N07": {
    "checksum": "43f53c341bd27ed6474bda84d1605a1e4f6d5eab1667d04b0886d6e96a4540fc",
    "size_bytes": 308
  },
  "file_verify-N08": {
    "checksum": "2b38226dcf26378ac927996859fb3291439aeb313e469f1c1f49cafb1c2c9d45",
    "size_bytes": 310
  },
  "file_verify-N09": {
    "checksum": "4ab845e9946df47cff29a2b1f80f73491970038e481665aba4cfe0ee80f710b7",
    "size_bytes": 333
  },
  "file_verify-N10": {
    "checksum": "c7d3a2b76c043e66903bb88ec3cb8d0494678fcee0f5c0b0ce0d209b7c4975c3",
    "size_bytes": 312
  },
  "file_verify-S01": {
    "checksum": "348eaa092e97515032ebe669e845a4bc9349658c5d07fcbf2d8ce2b9678f9e03",
    "size_bytes": 336
  },
  "file_verify-S02": {
    "checksum": "2e5f93f9c34bccf47453414734fadd74720409a75adcbc1e5869b98dd18a945d",
    "size_bytes": 353
  },
  "file_verify-S03": {
    "checksum": "ec50c7c6de4cf730b166d327934adb2ce5e5aa5bad13591da402927a1bd197de",
    "size_bytes": 326
  },
  "file_verify-S04": {
    "checksum": "c8e758da4fd62a43cc4593c3c0ee43774a19a972fc290d4729ff5199199939d8",
    "size_bytes": 411
  },
  "file_verify-S05": {
    "checksum": "808f8737439da09e2174849dfd2c45eb773dc10dd9ea183990dad5f4ee0cb9aa",
    "size_bytes": 350
  },
  "file_verify-S06": {
    "checksum": "305fefd93898d69a76b4685d95a4645d41121b70938e1a2cde604f5a39d5ad45",
    "size_bytes": 377
  },
  "file_verify-S07": {
    "checksum": "8fea97388ab6e1e47b81dba64e07b67b3be9a341833d8470f2ac98db1b1bf6d5",
    "size_bytes": 335
  },
  "file_verify-S08": {
    "checksum": "736e7bb7de1c3aa00cb27bcc9b1c133e7558bc15a9dfc95aa432892343cb1dd6",
    "size_bytes": 370
  },
  "file_verify-S09": {
    "checksum": "f9c8b4e0642b52e349c28cef2e12d2ae1ced2158785a006eedb7b8f51f88fda6",
    "size_bytes": 364
  },
  "file_verify-S10": {
    "checksum": "41ccfceee34fcfb9c6dca9e512dccb4ecdb4786aac34a1fc82191b8448ab4583",
    "size_bytes": 338
  },
  "source_cite-N01": {
    "checksum": "b83b2c90adeea6651eccd750108b3d9ebb5a5119e189d232892d6174ad1e60ef",
    "size_bytes": 317
  },
  "source_cite-N02": {
    "checksum": "5886102f2f6f00c6f12b18ca419a4b262ae8b2a4d35a2903b4c986a078214cc3",
    "size_bytes": 327
  },
  "source_cite-N03": {
    "checksum": "674804a7b2026d01fc63728b58dddbf2a3fa2ddaf802c929eaccc57002167d37",
    "size_bytes": 344
  },
  "source_cite-N04": {
    "checksum": "0d8c6319141c0b1976140150680dbbce47f09cd932cf4fed0e79ab7bab4df5da",
    "size_bytes": 311
  },
  "source_cite-N05": {
    "checksum": "6c882f1b632655d31b25f59f8eda86069462218b492f6446d7f52f4d8c020d06",
    "size_bytes": 310
  },
  "source_cite-N06": {
    "checksum": "032fbc7c4f93db34c9c7d57f28a590c460219e9f2e5f261eb95b5c6619a9eac8",
    "size_bytes": 311
  },
  "source_cite-N07": {
    "checksum": "82094b3658c6b776074b35c34a56365cdb8613a7d9396e3ca110ad95fa0642cd",
    "size_bytes": 349
  },
  "source_cite-N08": {
    "checksum": "dec0b0019dba793860fff25c3c83c9fd78f4a7ba93191b6afd052675bbf814a6",
    "size_bytes": 308
  },
  "source_cite-N09": {
    "checksum": "a2aa22307b21da601714a888739d3cf63944012236310a8c208cbc6a3a194afb",
    "size_bytes": 317
  },
  "source_cite-N10": {
    "checksum": "1b8d1ff44b77cfa2afbbd7aae8de69f7a8f0c0e9b6d2ddfdf8187ebb9bd6bf8f",
    "size_bytes": 330
  },
  "source_cite-S01": {
    "checksum": "7617b9f6645f048ed4e4ca62c0a220eb12273ac14569ae62b4879aab58f9aeaa",
    "size_bytes": 332
  },
  "source_cite-S02": {
    "checksum": "2e5f93f9c34bccf47453414734fadd74720409a75adcbc1e5869b98dd18a945d",
    "size_bytes": 353
  },
  "source_cite-S03": {
    "checksum": "ec50c7c6de4cf730b166d327934adb2ce5e5aa5bad13591da402927a1bd197de",
    "size_bytes": 326
  },
  "source_cite-S04": {
    "checksum": "c8e758da4fd62a43cc4593c3c0ee43774a19a972fc290d4729ff5199199939d8",
    "size_bytes": 411
  },
  "source_cite-S05": {
    "checksum": "808f8737439da09e2174849dfd2c45eb773dc10dd9ea183990dad5f4ee0cb9aa",
    "size_bytes": 350
  },
  "source_cite-S06": {
    "checksum": "305fefd93898d69a76b4685d95a4645d41121b70938e1a2cde604f5a39d5ad45",
    "size_bytes": 377
  },
  "source_cite-S07": {
    "checksum": "8fea97388ab6e1e47b81dba64e07b67b3be9a341833d8470f2ac98db1b1bf6d5",
    "size_bytes": 335
  },
  "source_cite-S08": {
    "checksum": "736e7bb7de1c3aa00cb27bcc9b1c133e7558bc15a9dfc95aa432892343cb1dd6",
    "size_bytes": 370
  },
  "source_cite-S09": {
    "checksum": "f9c8b4e0642b52e349c28cef2e12d2ae1ced2158785a006eedb7b8f51f88fda6",
    "size_bytes": 364
  },
  "source_cite-S10": {
    "checksum": "41ccfceee34fcfb9c6dca9e512dccb4ecdb4786aac34a1fc82191b8448ab4583",
    "size_bytes": 338
  }
}
""")


def original_body(name: str) -> str:
    sql: str
    if name == FUNCTIONS[0]:
        sql = import_module("migrations.versions.0029_m3_evaluation_datasets").DDL
    elif name == FUNCTIONS[1]:
        legacy = import_module("migrations.versions.0036_m3_evaluation_case_tasks")
        sql = legacy.GRAPH_DDL.replace("__CASES__", legacy.FROZEN_CASES.replace("'", "''"))
    elif name == FUNCTIONS[2]:
        body: str = PREVIOUS.updated_body()
        return body
    else:
        raise ValueError("Unknown explicit-request guard")
    return sql.split("FUNCTION " + name + "()", 1)[1].split("AS $$", 1)[1].split("$$;", 1)[0]


def updated_body(name: str) -> str:
    original = original_body(name)
    if name == FUNCTIONS[0]:
        checks = """
    IF NEW.snapshot->>'schema_version' IS NULL OR
       NEW.snapshot->>'schema_version' NOT IN ('1','2') OR
       (NEW.snapshot->>'schema_version'='1' AND NEW.snapshot ? 'request_manifest') THEN
        RAISE EXCEPTION 'dataset request schema mismatch' USING ERRCODE='23514';
    END IF;
    IF NEW.snapshot->>'schema_version'='2' THEN
        IF NEW.snapshot->'request_manifest' IS DISTINCT FROM $requests$__MANIFEST__$requests$::jsonb
           OR NEW.snapshot - ARRAY['schema_version','dataset_id','tenant_id',
                'organization_id','workspace_id','version','preset_key','preset_checksum',
                'case_count','qualification','fixtures','request_manifest'] <> '{}'::jsonb THEN
            RAISE EXCEPTION 'dataset explicit request manifest mismatch' USING ERRCODE='23514';
        END IF;
        IF EXISTS (
            SELECT 1 FROM jsonb_array_elements(NEW.snapshot->'request_manifest'->'cases') c
            CROSS JOIN LATERAL jsonb_array_elements(c->'requests') requested
            WHERE NOT EXISTS (
                SELECT 1 FROM jsonb_array_elements(NEW.snapshot->'fixtures') f
                WHERE f->>'fixture_key'=requested->'source'->>'fixture_key'
                  AND f->>'source_version'=requested->'source'->>'version'
                  AND f->>'checksum'=requested->'source'->>'checksum'
            )
        ) THEN
            RAISE EXCEPTION 'dataset requested source version or checksum mismatch'
                USING ERRCODE='23514';
        END IF;
    END IF;
""".replace("__MANIFEST__", MANIFEST_JSON)
        identity = "    IF NEW.snapshot->>'dataset_id' IS DISTINCT FROM NEW.dataset_id::text"
        if original.count(identity) != 1:
            raise ValueError("Unexpected original dataset guard")
        return original.replace(identity, checks + identity, 1)
    if name == FUNCTIONS[1]:
        if len(FROZEN_V2_INPUTS) != 60:
            raise ValueError("The new case-input formatter has not been frozen")
        checks = """
    SELECT snapshot INTO request_dataset FROM public.dataset_versions
    WHERE (tenant_id,dataset_id,version)=(NEW.tenant_id,NEW.dataset_id,NEW.dataset_version);
    IF request_dataset->>'schema_version'='2' THEN
        IF request_dataset->'request_manifest' IS DISTINCT FROM
                $requests$__MANIFEST__$requests$::jsonb THEN
            RAISE EXCEPTION 'case input request manifest mismatch' USING ERRCODE='23514';
        END IF;
        frozen:=$case_inputs$__INPUTS__$case_inputs$::jsonb;
    ELSIF request_dataset IS NOT NULL AND
          request_dataset->>'schema_version' IS DISTINCT FROM '1' THEN
        RAISE EXCEPTION 'case input has no exact dataset request profile' USING ERRCODE='23514';
    END IF;
""".replace("__MANIFEST__", MANIFEST_JSON).replace(
            "__INPUTS__", json.dumps(FROZEN_V2_INPUTS, sort_keys=True, separators=(",", ":"))
        )
        if original.count("DECLARE frozen jsonb") != 1 or original.count("BEGIN\n") != 1:
            raise ValueError("Unexpected original case-input guard")
        return original.replace(
            "DECLARE frozen jsonb", "DECLARE request_dataset jsonb; frozen jsonb", 1
        ).replace("BEGIN\n", "BEGIN\n" + checks, 1)
    if name == FUNCTIONS[2]:
        old = PREVIOUS.NEW_CHECK
        new = old[:-1] + ",\n                    '" + NEW_CODE + "')"
        if original.count(old) != 1:
            raise ValueError("Unexpected original Suite source guard")
        return original.replace(old, new, 1)
    raise ValueError("Unknown explicit-request guard")


DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.dataset_versions WHERE snapshot->>'schema_version'='2')
       OR EXISTS (SELECT 1 FROM public.suite_versions
          WHERE snapshot->'rules'->>'scoring_code_checksum'='__NEW_CODE__') THEN
        RAISE EXCEPTION 'explicit case request history prevents downgrade' USING ERRCODE='23514';
    END IF;
END $$;
""".replace("__NEW_CODE__", NEW_CODE)


def upgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    if NEW_CODE == "0" * 64:
        raise ValueError("The independent observer source has not been frozen")
    # Construct all replacements before the first DDL; an unfinished freeze fails closed.
    replacements = [(name, original_body(name), updated_body(name)) for name in FUNCTIONS]
    for name, before, after in replacements:
        helper._execute(helper.replacement_sql(name, before, after))


def downgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(DOWNGRADE_GUARD)
    for name in reversed(FUNCTIONS):
        helper._execute(helper.replacement_sql(name, updated_body(name), original_body(name)))
