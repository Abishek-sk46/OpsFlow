from rest_framework import serializers

from ai.core.registry import agent_registry


class AgentQuerySerializer(serializers.Serializer):
    message = serializers.CharField(required=True, max_length=4000)
    context = serializers.DictField(required=False, default=dict)
    constraints = serializers.DictField(required=False, default=dict)
    agent = serializers.CharField(required=False, allow_null=True, allow_blank=True)

    def validate_agent(self, value):
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if agent_registry.get(cleaned) is None:
            raise serializers.ValidationError(f"Unknown agent '{cleaned}'.")
        return cleaned
