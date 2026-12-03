"""M10 review fixes: always-signed actions keep at least one signature step."""
from superplanner.esig.policy import validate


def test_always_signed_actions_keep_a_step() -> None:
    for key in (("coa", "approve"), ("udi_device", "approve"), ("deviation", "approve"),
                ("validation_package", "approve"), ("customer_agreement", "approve")):
        assert validate(*key, [], "password") is not None
