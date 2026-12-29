"""Every validation worker (no-ops too), and the inspector, takes its policy or the policy's fields as keywords; policies forbid unknown fields."""

import pytest
from pydantic import ValidationError

from raggae.documents.validation import DecisionPolicy, DocumentInspector
from raggae.documents.validation.checks.active_content.csv import CsvActiveContentProbe
from raggae.documents.validation.checks.active_content.no import NoOpActiveContentProbe
from raggae.documents.validation.checks.capability.no import NoOpCapabilityProbe
from raggae.documents.validation.checks.content_type.no import NoOpContentTypeDetector
from raggae.documents.validation.checks.filename.no import NoOpFilenameValidator
from raggae.documents.validation.checks.identity.no import NoOpIdentityProbe
from raggae.documents.validation.checks.active_content.html import HtmlActiveContentProbe
from raggae.documents.validation.checks.active_content.ooxml import OoxmlActiveContentProbe
from raggae.documents.validation.checks.active_content.pdf import PdfActiveContentProbe
from raggae.documents.validation.checks.active_content.policy import ActiveContentPolicy
from raggae.documents.validation.checks.capability.pdf import PdfCapabilityProbe
from raggae.documents.validation.checks.capability.policy import CapabilityPolicy
from raggae.documents.validation.checks.content_type.policy import ContentTypePolicy
from raggae.documents.validation.checks.content_type.signature import SignatureContentTypeDetector
from raggae.documents.validation.checks.encryption.pdf import PdfEncryptionProbe
from raggae.documents.validation.checks.encryption.policy import EncryptionPolicy
from raggae.documents.validation.checks.filename.policy import FilenamePolicy
from raggae.documents.validation.checks.filename.strict import StrictFilenameValidator
from raggae.documents.validation.checks.identity.file import FileIdentityProbe
from raggae.documents.validation.checks.identity.policy import IdentityPolicy
from raggae.documents.validation.checks.resource_limits.archieve import ArchiveResourceProbe
from raggae.documents.validation.checks.resource_limits.image import ImageResourceProbe
from raggae.documents.validation.checks.resource_limits.pdf import PdfResourceProbe
from raggae.documents.validation.checks.resource_limits.policy import ArchiveLimits, ImageLimits, PdfLimits, TextLimits
from raggae.documents.validation.checks.resource_limits.text import TextResourceProbe

CONFIGURABLE = [
    (StrictFilenameValidator, FilenamePolicy, {"require_extension": False, "max_name_chars": 50}),
    (FileIdentityProbe, IdentityPolicy, {"max_bytes": 1_000, "compute_digest": False}),
    (SignatureContentTypeDetector, ContentTypePolicy, {"prefix_bytes": 16}),
    (PdfEncryptionProbe, EncryptionPolicy, {"accept_password_protected": False}),
    (PdfResourceProbe, PdfLimits, {"max_pages": 5}),
    (ArchiveResourceProbe, ArchiveLimits, {"max_entries": 5}),
    (ImageResourceProbe, ImageLimits, {"max_pixels": 1_000}),
    (TextResourceProbe, TextLimits, {"max_nesting_depth": 5}),
    (PdfActiveContentProbe, ActiveContentPolicy, {"allowed_reference_hosts": {"example.com"}}),
    (OoxmlActiveContentProbe, ActiveContentPolicy, {"allowed_reference_hosts": {"example.com"}}),
    (HtmlActiveContentProbe, ActiveContentPolicy, {"allowed_reference_hosts": {"example.com"}}),
    (CsvActiveContentProbe, ActiveContentPolicy, {"allowed_reference_hosts": {"example.com"}}),
    (PdfCapabilityProbe, CapabilityPolicy, {"sampled_pages": 1}),
    (DocumentInspector, DecisionPolicy, {"stop_on_first_rejection": False}),
    (NoOpFilenameValidator, FilenamePolicy, {"require_extension": False}),
    (NoOpIdentityProbe, IdentityPolicy, {"max_bytes": 1_000}),
    (NoOpContentTypeDetector, ContentTypePolicy, {"prefix_bytes": 16}),
    (NoOpActiveContentProbe, ActiveContentPolicy, {"allowed_reference_hosts": {"example.com"}}),
    (NoOpCapabilityProbe, CapabilityPolicy, {"sampled_pages": 1}),
]
IDS = [worker.__name__ for worker, _, _ in CONFIGURABLE]


@pytest.mark.parametrize("worker,policy,settings", CONFIGURABLE, ids=IDS)
def test_the_policys_fields_can_be_given_as_keywords(worker, policy, settings):
    assert worker(**settings)._policy == policy(**settings)
    assert worker()._policy == policy()


@pytest.mark.parametrize("worker,policy,settings", CONFIGURABLE, ids=IDS)
def test_a_policy_and_keywords_together_are_a_caller_error(worker, policy, settings):
    with pytest.raises(TypeError, match="not both"):
        worker(policy=policy(), **settings)


@pytest.mark.parametrize("worker,policy,settings", CONFIGURABLE, ids=IDS)
def test_an_unknown_keyword_is_rejected(worker, policy, settings):
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        worker(not_a_field=1)
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        policy(not_a_field=1)
