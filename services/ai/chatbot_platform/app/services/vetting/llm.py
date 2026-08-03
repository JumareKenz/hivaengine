"""
LLM integration for AI recommendations using AWS Bedrock.

Calls Claude Sonnet 4.5 via Bedrock to generate clinical/financial narratives
and overall recommendations based on deterministic check results.
"""

import asyncio
import json
import logging
import os
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)


class BedrockLLMClient:
    """
    AWS Bedrock client for Claude Sonnet 4.5.

    Uses boto3 bedrock-runtime client to invoke the model.
    Handles errors gracefully and returns fallback responses on failure.
    """

    def __init__(
        self,
        timeout_seconds: int = 15,
        region: Optional[str] = None,
    ):
        """
        Initialize Bedrock client.

        Args:
            timeout_seconds: Max time to wait for LLM response
            region: AWS region (defaults to AWS_DEFAULT_REGION env var)
        """
        self.timeout_seconds = timeout_seconds
        self.region = region or os.getenv("AWS_DEFAULT_REGION", "us-east-1")
        self.model_id = "anthropic.claude-sonnet-4-20250514"

        self._client = None

    def _get_client(self):
        """Lazy-load boto3 client."""
        if self._client is None:
            try:
                import boto3

                self._client = boto3.client(
                    "bedrock-runtime",
                    region_name=self.region,
                    aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID"),
                    aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY"),
                )
                logger.info(f"Initialized Bedrock client for {self.region}")
            except Exception as e:
                logger.error(f"Failed to initialize Bedrock client: {e}")
                raise

        return self._client

    async def generate_recommendation(
        self,
        claim_summary: Dict,
        check_results: List[Dict],
    ) -> Dict:
        """
        Generate AI recommendation based on vetting results.

        Args:
            claim_summary: High-level claim data
            check_results: List of check results (each is a CheckResult.to_dict())

        Returns:
            Dictionary with:
                - narrative: 2-4 sentence explanation
                - overall_recommendation: APPROVE | QUERY | REJECT
                - confidence: HIGH | MEDIUM | LOW
                - key_concerns: List of main issues
                - generated_by: Model identifier or "rule-based fallback"
        """
        try:
            # Build prompt
            prompt = self._build_prompt(claim_summary, check_results)

            # Call Bedrock with timeout
            response = await asyncio.wait_for(
                self._invoke_bedrock(prompt),
                timeout=self.timeout_seconds,
            )

            return response

        except asyncio.TimeoutError:
            logger.warning(f"Bedrock call timed out after {self.timeout_seconds}s")
            return self._fallback_response(check_results, reason="timeout")

        except Exception as e:
            logger.error(f"Bedrock call failed: {e}")
            return self._fallback_response(check_results, reason=str(e))

    def _build_prompt(self, claim_summary: Dict, check_results: List[Dict]) -> str:
        """
        Build structured prompt for Claude.

        Provides deterministic check results and asks for synthesis.
        """
        checks_text = "\n".join([
            f"- {check['check_name']}: {check['status']} — {check['remark_text']}"
            for check in check_results
        ])

        prompt = f"""You are a medical claims adjudication assistant reviewing a health insurance claim.

**Claim Summary:**
- Claim ID: {claim_summary.get('claim_id')}
- Enrollee: {claim_summary.get('enrollee_id')}
- Facility: {claim_summary.get('facility', 'Unknown')}
- Total Submitted: ₦{claim_summary.get('total_submitted_amount', 0):,.2f}
- Total Recommended: ₦{claim_summary.get('total_recommended_amount', 0):,.2f}
- Service Lines: {claim_summary.get('service_line_count', 0)}

**Vetting Check Results:**
{checks_text}

Based on these deterministic checks, provide a professional recommendation in JSON format:

{{
  "narrative": "2-4 sentence clinical/financial summary for the adjuster",
  "overall_recommendation": "APPROVE | QUERY | REJECT",
  "confidence": "HIGH | MEDIUM | LOW",
  "key_concerns": ["list", "of", "main", "issues"]
}}

Guidelines:
- APPROVE if all checks PASS
- REJECT if any check FAIL indicates fraud or ineligibility
- QUERY if checks indicate need for additional documentation or clarification
- Confidence HIGH when decision is clear, MEDIUM/LOW when borderline
- Use professional clinical and financial language
- Focus on actionable guidance for the claims officer

Respond ONLY with valid JSON, no markdown formatting."""

        return prompt

    @staticmethod
    def _use_shared_llm_client() -> bool:
        """
        DISABLED by default. When enabled, _invoke_bedrock delegates text
        generation to shared.llm.SharedLLMClient's Bedrock provider instead
        of this file's own boto3 call. Read directly via os.getenv (matching
        this file's existing config style — it never used app.core.config)
        rather than reusing chatbot_platform's USE_SHARED_LLM_CLIENT flag
        (Milestone 6), so this call path can be tested/rolled back
        independently of the general chat LLM migration.
        See /root/.claude/plans/splendid-conjuring-dream.md ("Milestone 10").

        One known fidelity difference: the native path sends topP=0.95;
        shared.llm's Bedrock provider only supports temperature/maxTokens
        (no other caller needs topP), so that parameter is dropped on the
        shared-client path. 0.95 barely constrains nucleus sampling, so this
        is unlikely to matter in practice, but it's a real difference.
        """
        return os.getenv("VETTING_USE_SHARED_LLM_CLIENT", "false").strip().lower() in ("true", "1", "yes")

    async def _invoke_bedrock_native(self, prompt: str) -> str:
        """Original boto3-direct implementation. Returns raw text."""
        client = self._get_client()

        # Run sync boto3 call in thread pool
        loop = asyncio.get_event_loop()
        response = await loop.run_in_executor(
            None,
            lambda: client.converse(
                modelId=self.model_id,
                messages=[
                    {
                        "role": "user",
                        "content": [{"text": prompt}],
                    }
                ],
                inferenceConfig={
                    "maxTokens": 1000,
                    "temperature": 0.3,
                    "topP": 0.95,
                },
            ),
        )

        # Extract text response
        output = response.get("output", {})
        message = output.get("message", {})
        content = message.get("content", [])

        if not content:
            raise ValueError("Empty response from Bedrock")

        return content[0].get("text", "")

    async def _invoke_bedrock_via_shared_client(self, prompt: str) -> str:
        """USE_SHARED_LLM_CLIENT path. Imported lazily so the default (flag
        off) path never requires shared.llm's dependencies (tenacity)."""
        from shared.llm import ProviderSpec, SharedLLMClient

        client = SharedLLMClient(
            providers=[
                ProviderSpec(name="bedrock", kind="bedrock", model=self.model_id, region=self.region)
            ],
            timeout=float(self.timeout_seconds),
        )
        return await client.generate(prompt, temperature=0.3, max_tokens=1000)

    async def _invoke_bedrock(self, prompt: str) -> Dict:
        """
        Call Bedrock (native boto3 or shared.llm, per _use_shared_llm_client)
        and parse the JSON recommendation out of the response text.

        Returns parsed JSON response or raises exception.
        """
        if self._use_shared_llm_client():
            text = await self._invoke_bedrock_via_shared_client(prompt)
        else:
            text = await self._invoke_bedrock_native(prompt)

        # Parse JSON
        # Handle markdown code blocks if model ignores instructions
        text = text.strip()
        if text.startswith("```json"):
            text = text[7:]
        if text.startswith("```"):
            text = text[3:]
        if text.endswith("```"):
            text = text[:-3]
        text = text.strip()

        result = json.loads(text)

        # Add metadata
        result["generated_by"] = f"claude-sonnet-4-5 via bedrock"

        logger.info(
            f"Bedrock recommendation: {result.get('overall_recommendation')} "
            f"(confidence: {result.get('confidence')})"
        )

        return result

    def _fallback_response(self, check_results: List[Dict], reason: str) -> Dict:
        """
        Generate rule-based fallback when LLM is unavailable.

        Uses simple heuristics based on check statuses.
        """
        fail_count = sum(1 for c in check_results if c["status"] == "FAIL")
        query_count = sum(1 for c in check_results if c["status"] == "QUERY")
        pass_count = sum(1 for c in check_results if c["status"] == "PASS")

        # Determine overall recommendation
        if fail_count > 0:
            overall_recommendation = "REJECT"
            confidence = "HIGH" if fail_count > 2 else "MEDIUM"
        elif query_count > 0:
            overall_recommendation = "QUERY"
            confidence = "MEDIUM"
        else:
            overall_recommendation = "APPROVE"
            confidence = "HIGH"

        # Extract key concerns
        key_concerns = [
            check["remark_text"]
            for check in check_results
            if check["status"] in ["FAIL", "QUERY"]
        ][:3]  # Top 3 concerns

        # Build narrative
        if overall_recommendation == "APPROVE":
            narrative = f"All {pass_count} vetting checks passed. Claim meets policy requirements and pricing guidelines."
        elif overall_recommendation == "REJECT":
            narrative = f"{fail_count} critical issues identified. Claim requires rejection or significant adjustment."
        else:
            narrative = f"{query_count} items require clarification. Request additional documentation from provider."

        return {
            "narrative": narrative,
            "overall_recommendation": overall_recommendation,
            "confidence": confidence,
            "key_concerns": key_concerns,
            "generated_by": f"rule-based fallback ({reason})",
        }
