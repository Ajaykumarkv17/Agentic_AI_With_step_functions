from aws_cdk import (
    CfnOutput,
    Duration,
    Stack,
    aws_lambda as _lambda,
    aws_stepfunctions as sfn,
    aws_stepfunctions_tasks as tasks,
)
from constructs import Construct


class OrchestrationStackProps:
    """Props for OrchestrationStack accepting Lambda function references from ComputeStack."""

    def __init__(
        self,
        trip_resolver_fn: _lambda.IFunction,
        destination_researcher_fn: _lambda.IFunction,
        budget_optimizer_fn: _lambda.IFunction,
        weather_analyzer_fn: _lambda.IFunction,
        experience_curator_fn: _lambda.IFunction,
        merge_fn: _lambda.IFunction,
        fallback_fn: _lambda.IFunction,
        status_update_fn: _lambda.IFunction,
    ) -> None:
        self.trip_resolver_fn = trip_resolver_fn
        self.destination_researcher_fn = destination_researcher_fn
        self.budget_optimizer_fn = budget_optimizer_fn
        self.weather_analyzer_fn = weather_analyzer_fn
        self.experience_curator_fn = experience_curator_fn
        self.merge_fn = merge_fn
        self.fallback_fn = fallback_fn
        self.status_update_fn = status_update_fn


class OrchestrationStack(Stack):
    """Stack for the Step Functions state machine.

    Standard workflow::

        ValidateInput -> UpdateStatusStarted -> ResolveTrip
            -> ParallelResearch (destination, weather, experiences)
            -> BudgetOptimizer (prices the real fares and stays found above)
            -> MergeResults -> UpdateStatusComplete

    Every agent has Retry plus a Catch that routes to the fallback handler.
    A failure that cannot be recovered marks the itinerary ``failed`` so the
    UI stops polling.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        orchestration_props: OrchestrationStackProps | None = None,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        if orchestration_props is None:
            return

        self._props = orchestration_props
        self.state_machine = self._build_state_machine()

        CfnOutput(
            self,
            "StateMachineArn",
            value=self.state_machine.state_machine_arn,
            description="Step Functions state machine ARN",
            export_name="TravelConciergeStateMachineArn",
        )

    def _build_state_machine(self) -> sfn.StateMachine:
        validate_input = sfn.Pass(
            self,
            "ValidateInput",
            comment="Structure the trip request input for downstream agents",
            parameters={
                "itinerary_id.$": "$.itinerary_id",
                "trip_request.$": "$.trip_request",
            },
        )

        update_status_started = self._create_status_update_task("UpdateStatusStarted", status="started")

        mark_failed = self._create_status_update_task("UpdateStatusFailed", status="failed").next(
            sfn.Fail(self, "WorkflowFailed", error="TripPlanningFailed", cause="A required step failed after retries")
        )

        resolve_trip = tasks.LambdaInvoke(
            self,
            "ResolveTrip",
            lambda_function=self._props.trip_resolver_fn,
            comment="Resolve the free-text request into one base destination",
            payload=sfn.TaskInput.from_object({
                "itinerary_id.$": "$.itinerary_id",
                "trip_request.$": "$.trip_request",
            }),
            result_path="$.trip_request",
            payload_response_only=True,
        )
        resolve_trip.add_retry(
            errors=["Lambda.ServiceException", "Lambda.TooManyRequestsException", "States.Timeout"],
            interval=Duration.seconds(2),
            max_attempts=2,
            backoff_rate=2.0,
        )
        resolve_trip.add_catch(handler=mark_failed, errors=["States.ALL"], result_path="$.error")

        parallel_research = self._build_parallel_research()
        parallel_research.add_catch(handler=mark_failed, errors=["States.ALL"], result_path="$.error")

        budget_task, budget_fallback = self._build_budget_tasks()

        merge_results = tasks.LambdaInvoke(
            self,
            "MergeResults",
            lambda_function=self._props.merge_fn,
            comment="Merge all agent outputs into a cohesive itinerary and persist to storage",
            payload=sfn.TaskInput.from_object({
                "itinerary_id.$": "$.itinerary_id",
                "trip_request.$": "$.trip_request",
                "agent_outputs.$": "$.agent_outputs",
                "budget_output.$": "$.budget_output",
            }),
            result_path="$.merge_result",
            payload_response_only=True,
        )
        merge_results.add_catch(handler=mark_failed, errors=["States.ALL"], result_path="$.error")

        update_status_complete = self._create_status_update_task("UpdateStatusComplete", status="completed")

        definition = (
            validate_input
            .next(update_status_started)
            .next(resolve_trip)
            .next(parallel_research)
            .next(budget_task)
            .next(merge_results)
            .next(update_status_complete)
        )
        budget_fallback.next(merge_results)

        return sfn.StateMachine(
            self,
            "TravelConciergeWorkflow",
            definition_body=sfn.DefinitionBody.from_chainable(definition),
            state_machine_type=sfn.StateMachineType.STANDARD,
            timeout=Duration.seconds(600),
            comment="AI Travel Concierge: resolve, research the live web in parallel, price, merge",
        )

    def _create_status_update_task(self, state_id: str, status: str) -> tasks.LambdaInvoke:
        return tasks.LambdaInvoke(
            self,
            state_id,
            lambda_function=self._props.status_update_fn,
            comment=f"Update workflow status to '{status}'",
            payload=sfn.TaskInput.from_object({
                "itinerary_id.$": "$.itinerary_id",
                "status": status,
            }),
            result_path=sfn.JsonPath.DISCARD,
            payload_response_only=True,
        )

    def _fallback_task(self, state_id: str, agent_key: str, result_path: str) -> tasks.LambdaInvoke:
        return tasks.LambdaInvoke(
            self,
            state_id,
            lambda_function=self._props.fallback_fn,
            comment=f"Fallback handler for {agent_key}",
            payload=sfn.TaskInput.from_object({
                "itinerary_id.$": "$.itinerary_id",
                "trip_request.$": "$.trip_request",
                "agent_name": agent_key,
                "error.$": "$.error",
            }),
            payload_response_only=True,
            result_path=result_path,
        )

    @staticmethod
    def _add_agent_retry(task: tasks.LambdaInvoke) -> None:
        # One retry (two attempts in total): web research is slow, so keep the worst case bounded.
        task.add_retry(
            errors=["States.TaskFailed", "States.Timeout"],
            interval=Duration.seconds(2),
            max_attempts=1,
            backoff_rate=2.0,
            jitter_strategy=sfn.JitterType.FULL,
        )

    def _build_parallel_research(self) -> sfn.Parallel:
        parallel = sfn.Parallel(
            self,
            "ParallelResearch",
            comment="Research destination, weather and experiences concurrently (web-grounded)",
            result_path="$.agent_outputs",
        )
        for state_prefix, agent_key, agent_fn in [
            ("DestinationResearcher", "destination_researcher", self._props.destination_researcher_fn),
            ("WeatherAnalyzer", "weather_analyzer", self._props.weather_analyzer_fn),
            ("ExperienceCurator", "experience_curator", self._props.experience_curator_fn),
        ]:
            parallel.branch(self._build_agent_branch(state_prefix, agent_key, agent_fn))
        return parallel

    def _build_agent_branch(self, state_prefix: str, agent_key: str, agent_fn: _lambda.IFunction) -> sfn.Chain:
        fallback_task = self._fallback_task(f"{state_prefix}Fallback", agent_key, result_path="$")

        agent_task = tasks.LambdaInvoke(
            self,
            f"{state_prefix}Invoke",
            lambda_function=agent_fn,
            comment=f"Invoke {state_prefix} agent",
            payload=sfn.TaskInput.from_object({
                "itinerary_id.$": "$.itinerary_id",
                "trip_request.$": "$.trip_request",
            }),
            payload_response_only=True,
            result_path="$",
        )
        self._add_agent_retry(agent_task)
        agent_task.add_catch(handler=fallback_task, errors=["States.ALL"], result_path="$.error")
        return sfn.Chain.start(agent_task)

    def _build_budget_tasks(self) -> tuple[tasks.LambdaInvoke, tasks.LambdaInvoke]:
        budget_fallback = self._fallback_task("BudgetOptimizerFallback", "budget_optimizer", result_path="$.budget_output")
        budget_task = tasks.LambdaInvoke(
            self,
            "BudgetOptimizerInvoke",
            lambda_function=self._props.budget_optimizer_fn,
            comment="Price the real fares and stays found by the Destination Researcher",
            payload=sfn.TaskInput.from_object({
                "itinerary_id.$": "$.itinerary_id",
                "trip_request.$": "$.trip_request",
                "destination_output.$": "$.agent_outputs[0]",
            }),
            payload_response_only=True,
            result_path="$.budget_output",
        )
        self._add_agent_retry(budget_task)
        budget_task.add_catch(handler=budget_fallback, errors=["States.ALL"], result_path="$.error")
        return budget_task, budget_fallback
