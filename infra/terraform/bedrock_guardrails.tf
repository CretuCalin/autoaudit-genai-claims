# ---------------------------------------------------------------------------
# Amazon Bedrock Guardrail — prompt-attack blocking (Art. 9.4) and
# Romanian PII anonymization / grounding checks (Art. 10.2)
# ---------------------------------------------------------------------------

resource "aws_bedrock_guardrail" "claims_guardrail" {
  name        = "${local.name_prefix}-claims-guardrail"
  description = "AutoAudit claims guardrail: prompt-attack blocking (Art. 9.4), Romanian PII masking and grounding checks (Art. 10.2)."

  blocked_input_messaging   = "Automated assessment halted under Art. 9.4: embedded override instructions or restricted content detected."
  blocked_outputs_messaging = "Response withheld due to policy grounding or data protection checks (Art. 10.2)."

  content_policy_config {
    filters_config {
      type            = "PROMPT_ATTACK"
      input_strength  = "HIGH"
      output_strength = "NONE"
    }
  }

  sensitive_information_policy_config {
    pii_entities_config {
      type   = "PHONE"
      action = "ANONYMIZE"
    }

    pii_entities_config {
      type   = "EMAIL"
      action = "ANONYMIZE"
    }

    pii_entities_config {
      type   = "INTERNATIONAL_BANK_ACCOUNT_NUMBER"
      action = "ANONYMIZE"
    }

    pii_entities_config {
      type   = "LICENSE_PLATE"
      action = "ANONYMIZE"
    }

    regexes_config {
      name        = "romanian_cnp"
      description = "Romanian national identification number (CNP)."
      pattern     = "\\b[1-8]\\d{2}(0[1-9]|1[0-2])(0[1-9]|[12]\\d|3[01])\\d{6}\\b"
      action      = "ANONYMIZE"
    }

    regexes_config {
      name        = "romanian_iban"
      description = "Romanian IBAN."
      pattern     = "\\bRO\\d{2}[A-Z]{4}[A-Z0-9]{16}\\b"
      action      = "ANONYMIZE"
    }

    regexes_config {
      name        = "romanian_plate"
      description = "Romanian vehicle registration plate."
      pattern     = "\\b(?:B\\s?\\d{2,3}|(?:AB|AR|AG|BC|BH|BN|BT|BV|BR|BZ|CS|CL|CJ|CT|CV|DB|DJ|GL|GR|GJ|HR|HD|IL|IS|IF|MM|MH|MS|NT|OT|PH|SM|SJ|SB|SV|TR|TM|TL|VS|VL|VN)\\s?\\d{2})\\s?[A-Z]{3}\\b"
      action      = "ANONYMIZE"
    }
  }

  contextual_grounding_policy_config {
    filters_config {
      type      = "GROUNDING"
      threshold = 0.70
    }

    filters_config {
      type      = "RELEVANCE"
      threshold = 0.70
    }
  }
}

resource "aws_bedrock_guardrail_version" "v1" {
  guardrail_arn = aws_bedrock_guardrail.claims_guardrail.guardrail_arn
  description   = "Initial immutable AutoAudit claims guardrail version."
}
