"""Practice areas: edit this file to change stages and case fields.

Fields are (key, label, type); type is text, textarea, date or money-as-text.
Values live in matters.details as JSON, so adding a field needs no migration.
"""
AREAS = {
    "personal_injury": {
        "label": "Personal injury",
        "stages": ["Investigation", "Treatment", "Demand", "Negotiation", "Suit filed", "Discovery",
                   "Mediation", "Trial", "Settlement and liens"],
        "fields": [("incident_date", "Date of incident", "date"), ("incident_place", "Place of incident", "text"),
                   ("insurer", "Insurer and adjuster", "text"), ("claim_number", "Claim number", "text"),
                   ("policy_limits", "Policy limits", "text"), ("last_offer", "Last demand / offer", "text"),
                   ("injuries", "Injuries and treatment", "textarea"), ("liens", "Liens", "textarea")],
    },
    "litigation": {
        "label": "Civil litigation",
        "stages": ["Pre-suit", "Pleadings", "Discovery", "Motions", "Mediation", "Trial", "Post-trial", "Appeal"],
        "fields": [("our_side", "We represent (plaintiff, defendant...)", "text"), ("claims", "Claims and defenses", "textarea"),
                   ("filed_date", "Date filed", "date"), ("served_date", "Date served", "date"),
                   ("amount_at_issue", "Amount at issue", "text")],
    },
    "family": {
        "label": "Family",
        "stages": ["Consultation", "Petition", "Temporary orders", "Discovery", "Mediation", "Trial", "Judgment", "Post-judgment"],
        "fields": [("proceeding", "Type of proceeding", "text"), ("marriage_date", "Date of marriage", "date"),
                   ("separation_date", "Date of separation", "date"), ("custody", "Custody and support issues", "textarea"),
                   ("orders", "Orders in effect", "textarea")],
    },
    "criminal": {
        "label": "Criminal defense",
        "stages": ["Investigation", "Arraignment", "Discovery", "Pretrial motions", "Plea negotiation", "Trial", "Sentencing", "Appeal"],
        "fields": [("charges", "Charges", "textarea"), ("arrest_date", "Date of arrest", "date"),
                   ("custody_status", "Custody / bail status", "text"), ("prosecutor", "Prosecutor", "text"),
                   ("plea_offer", "Plea offer and expiry", "text")],
    },
    "business": {
        "label": "Business",
        "stages": ["Scoping", "Drafting", "Negotiation", "Signing", "Post-closing", "Ongoing counsel"],
        "fields": [("entity", "Entity and state of formation", "text"), ("transaction", "Transaction", "text"),
                   ("target_date", "Target signing date", "date"), ("deal_value", "Deal value", "text")],
    },
    "real_estate": {
        "label": "Real estate",
        "stages": ["Contract", "Due diligence", "Title review", "Financing", "Closing", "Post-closing"],
        "fields": [("property", "Property address", "text"), ("parcel", "Parcel / lot number", "text"),
                   ("price", "Purchase price", "text"), ("closing_date", "Closing date", "date"),
                   ("title_company", "Title company", "text"), ("lender", "Lender", "text")],
    },
    "estates": {
        "label": "Estates and probate",
        "stages": ["Planning", "Drafting", "Execution", "Petition", "Administration", "Accounting", "Distribution"],
        "fields": [("decedent", "Testator / decedent", "text"), ("death_date", "Date of death", "date"),
                   ("fiduciary", "Executor / trustee", "text"), ("instruments", "Instruments and location of originals", "textarea"),
                   ("beneficiaries", "Beneficiaries", "textarea")],
    },
}
PARTY_ROLES = ["Opposing party", "Opposing counsel", "Co-party", "Related person or company", "Witness", "Expert",
               "Insurer", "Beneficiary", "Judge", "Other"]
DEADLINE_KINDS = ["Court date", "Filing deadline", "Discovery deadline", "Statute of limitations", "Meeting", "Task"]
NOTE_KINDS = ["Note", "Phone call", "Meeting", "Email", "Court appearance", "Research"]
DOC_CATEGORIES = ["Correspondence", "Pleading", "Discovery", "Evidence", "Contract", "Court order", "Medical",
                  "Financial", "Research", "Engagement letter", "Other"]
STATUSES = {"intake": "Intake", "open": "Open", "on_hold": "On hold", "closed": "Closed", "declined": "Declined"}
FEE_TYPES = {"hourly": "Hourly", "flat": "Flat fee", "contingency": "Contingency"}
ROLES = {"admin": "Administrator", "attorney": "Attorney", "staff": "Staff"}
PAYMENT_METHODS = ["Check", "ACH / wire", "Card", "Cash", "Transfer from trust", "Other"]
