"""Tests for the OrchestrationStack Step Functions state machine definition."""
import json

import aws_cdk as cdk
import aws_cdk.assertions as assertions
from aws_cdk import aws_lambda as _lambda

from cdk.stacks.orchestration_stack import OrchestrationStack, OrchestrationStackProps


def _create_test_stack() -> tuple[cdk.App, OrchestrationStack]:
    """Create a test stack with stub Lambda functions wired into OrchestrationStack."""
    app = cdk.App()
    helper = cdk.Stack(app, "HelperStack")

    def make_fn(fn_id: str) -> _lambda.Function:
        return _lambda.Function(
            helper,
            fn_id,
            runtime=_lambda.Runtime.PYTHON_3_12,
            handler="handler.handler",
            code=_lambda.Code.from_inline("def handler(event, ctx): pass"),
        )

    props = OrchestrationStackProps(
        trip_resolver_fn=make_fn("TripResolverFn"),
        destination_researcher_fn=make_fn("DestResearcherFn"),
        budget_optimizer_fn=make_fn("BudgetOptimizerFn"),
        weather_analyzer_fn=make_fn("WeatherAnalyzerFn"),
        experience_curator_fn=make_fn("ExperienceCuratorFn"),
        merge_fn=make_fn("MergeFn"),
        fallback_fn=make_fn("FallbackFn"),
        status_update_fn=make_fn("StatusUpdateFn"),
    )
    stack = OrchestrationStack(app, "TestOrchestrationStack", orchestration_props=props)
    return app, stack


def _definition(stack: OrchestrationStack) -> dict:
    template = assertions.Template.from_stack(stack)
    resources = template.find_resources("AWS::StepFunctions::StateMachine")
    assert len(resources) == 1
    sm_resource = list(resources.values())[0]
    return json.loads(_resolve_definition(sm_resource["Properties"]["DefinitionString"]))


def test_state_machine_is_created_and_standard():
    _, stack = _create_test_stack()
    template = assertions.Template.from_stack(stack)
    template.resource_count_is("AWS::StepFunctions::StateMachine", 1)
    template.has_resource_properties("AWS::StepFunctions::StateMachine", {"StateMachineType": "STANDARD"})


def test_definition_has_all_states():
    _, stack = _create_test_stack()
    states = _definition(stack)["States"]
    for name in (
        "ValidateInput", "UpdateStatusStarted", "ResolveTrip", "ParallelResearch",
        "BudgetOptimizerInvoke", "BudgetOptimizerFallback", "MergeResults",
        "UpdateStatusComplete", "UpdateStatusFailed", "WorkflowFailed",
    ):
        assert name in states, f"missing state {name}"


def test_workflow_chain_order():
    definition = _definition(_create_test_stack()[1])
    states = definition["States"]
    assert definition["StartAt"] == "ValidateInput"
    assert states["ValidateInput"]["Next"] == "UpdateStatusStarted"
    assert states["UpdateStatusStarted"]["Next"] == "ResolveTrip"
    assert states["ResolveTrip"]["Next"] == "ParallelResearch"
    assert states["ParallelResearch"]["Next"] == "BudgetOptimizerInvoke"
    assert states["BudgetOptimizerInvoke"]["Next"] == "MergeResults"
    assert states["BudgetOptimizerFallback"]["Next"] == "MergeResults"
    assert states["MergeResults"]["Next"] == "UpdateStatusComplete"
    assert states["UpdateStatusComplete"].get("End") is True


def test_resolver_replaces_trip_request_with_enriched_version():
    states = _definition(_create_test_stack()[1])["States"]
    assert states["ResolveTrip"]["ResultPath"] == "$.trip_request"


def test_parallel_state_has_three_research_branches():
    parallel = _definition(_create_test_stack()[1])["States"]["ParallelResearch"]
    assert parallel["Type"] == "Parallel"
    assert len(parallel["Branches"]) == 3


def test_budget_runs_after_research_and_receives_destination_output():
    states = _definition(_create_test_stack()[1])["States"]
    budget = states["BudgetOptimizerInvoke"]
    assert budget["ResultPath"] == "$.budget_output"
    assert budget["Parameters"]["destination_output.$"] == "$.agent_outputs[0]"


def test_agent_branches_have_retry_and_catch():
    parallel = _definition(_create_test_stack()[1])["States"]["ParallelResearch"]
    for branch in parallel["Branches"]:
        invoke_state = branch["States"][branch["StartAt"]]
        custom = [r for r in invoke_state["Retry"] if "States.TaskFailed" in r.get("ErrorEquals", [])]
        assert len(custom) == 1
        assert "States.Timeout" in custom[0]["ErrorEquals"]
        assert custom[0]["MaxAttempts"] == 1
        catch = invoke_state["Catch"][0]
        assert "States.ALL" in catch["ErrorEquals"]
        assert catch["ResultPath"] == "$.error"
        assert catch["Next"] in branch["States"]


def test_fallback_receives_snake_case_agent_keys():
    parallel = _definition(_create_test_stack()[1])["States"]["ParallelResearch"]
    keys = set()
    for branch in parallel["Branches"]:
        for name, state in branch["States"].items():
            if name.endswith("Fallback"):
                keys.add(state["Parameters"]["agent_name"])
    assert keys == {"destination_researcher", "weather_analyzer", "experience_curator"}


def test_unrecoverable_failures_mark_the_itinerary_failed():
    states = _definition(_create_test_stack()[1])["States"]
    for name in ("ResolveTrip", "ParallelResearch", "MergeResults"):
        catch = states[name]["Catch"][0]
        assert catch["Next"] == "UpdateStatusFailed"
    assert states["UpdateStatusFailed"]["Next"] == "WorkflowFailed"
    assert states["WorkflowFailed"]["Type"] == "Fail"


def test_no_state_machine_without_props():
    app = cdk.App()
    stack = OrchestrationStack(app, "EmptyStack")
    assertions.Template.from_stack(stack).resource_count_is("AWS::StepFunctions::StateMachine", 0)


def _resolve_definition(definition_string: dict) -> str:
    """Resolve a CloudFormation Fn::Join into a plain string for testing.

    Intrinsic functions (Ref, Fn::GetAtt, Fn::ImportValue) are replaced with a
    placeholder ARN so the JSON can be parsed.
    """
    if "Fn::Join" in definition_string:
        separator, parts = definition_string["Fn::Join"]
        resolved = [
            part if isinstance(part, str)
            else "arn:aws:lambda:us-east-1:123456789012:function:placeholder" if isinstance(part, dict)
            else str(part)
            for part in parts
        ]
        return separator.join(resolved)
    return json.dumps(definition_string)
