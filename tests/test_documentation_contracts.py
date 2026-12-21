from tools import check_documentation_contracts


def test_normative_documentation_matches_executable_contracts():
    assert check_documentation_contracts.find_documentation_contract_issues() == ()


def test_llm_docs_and_canonical_audit_labels_are_validated():
    issues: list[check_documentation_contracts.DocumentationContractIssue] = []
    check_documentation_contracts._validate_llm_docs(issues)
    assert issues == []
