"""Keyword table of the Night Watch Rule Language (Rule Language section 2).

KNOWN_FACTS is the set of every fact keyword a rule may read (event fields, built-in facts, features with the
{N} placeholder expanded only to the listed windows). Anything else counts as a missing fact.
KEYWORD_TABLE_TEXT is the human-readable table, copied from the spec, for use in an LLM prompt.
"""

EVENT_TYPES = (
    "LOGIN", "DEVICE_CHANGE", "SIM_SWAP", "PASSWORD_RESET", "BENEFICIARY_ADD", "TRANSFER", "MFS_CASHOUT",
    "CARD_TXN", "BILL_PAY", "SALARY_CREDIT", "REMITTANCE_IN", "ANALYST_VERDICT",
)

EVENT_FIELD_FACTS = frozenset(
    "event." + path
    for path in (
        "type", "amount", "account_id", "customer.id", "customer.segment", "customer.age_band",
        "customer.account_age_days", "customer.last_active_days", "customer.avg_monthly_out",
        "customer.home_geo", "geo", "device_id", "rail", "memo", "counterparty.account_id",
        "counterparty.bank", "counterparty.name", "counterparty.first_seen", "agent_id", "card_id",
        "merchant.id", "merchant.category", "merchant.country", "entry_mode", "biller_category", "source",
        "source_country", "success", "old_device_id", "new_device_id", "method", "beneficiary.account_id",
        "beneficiary.bank", "beneficiary.name", "ref_seq", "verdict",
    )
)

BUILTIN_FACTS = frozenset({
    "account.balance",
    "txn.hour",
    "txn.geo_is_home",
    "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new",
    "counterparty.first_seen_days",
    "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
})

# Features with a {N} placeholder in the table, and the only windows defined for them.
FEATURE_WINDOWS = {
    "f.failed_logins_{N}m": (20, 30, 45, 60),
    "f.out_count_{N}m": (10, 15, 20, 25, 30),
    "f.out_sum_{N}m": (15, 30, 60, 90),
}

FIXED_FEATURES = frozenset({
    "f.agents_90m", "f.bills_20m", "f.card_30m", "f.card_cnt_5m", "f.card_count_10m", "f.card_max_120m",
    "f.card_max_30m", "f.card_txn_15m", "f.cash_count_60m", "f.cash_max_45m", "f.cashouts_10m",
    "f.cp_senders_30m", "f.cust_amt_60m", "f.dev_big_60m", "f.dev_fail_30m", "f.dev_people_60m",
    "f.devices_60m", "f.failed_25m", "f.last_memo", "f.last_out_memo", "f.last_reset_method",
    "f.mins_since_device_change", "f.mins_since_fail", "f.mins_since_login", "f.mins_since_out",
    "f.mins_since_reset", "f.mins_since_sim_swap", "f.new_device", "f.out_cnt_60m", "f.out_new_sum_90m",
    "f.out_sum_30m_inc", "f.payers_60m", "f.senders_15m", "f.senders_to_cp_60m", "f.small_card_10m",
    "f.tr_max_60m",
})

EXPANDED_FEATURES = frozenset(
    template.replace("{N}", str(n)) for template, windows in FEATURE_WINDOWS.items() for n in windows
)

FEATURE_FACTS = FIXED_FEATURES | EXPANDED_FEATURES

KNOWN_FACTS = frozenset(EVENT_FIELD_FACTS | BUILTIN_FACTS | FEATURE_FACTS)

KEYWORD_TABLE_TEXT = """\
EVENT TYPES (keyword (plain name): meaning)
LOGIN (login): The customer tried to log in, on a device, from a place; success says whether it worked.
DEVICE_CHANGE (device change): The customer moved the account from an old device to a new one.
SIM_SWAP (SIM swap): The customer’s SIM card was replaced.
PASSWORD_RESET (password reset): The customer’s password was reset, by a method such as SMS_OTP or CALL_CENTER.
BENEFICIARY_ADD (beneficiary add): The customer saved a new payee (beneficiary).
TRANSFER (transfer): Money sent from the customer’s account to a payee account, at this bank or another, over a rail.
MFS_CASHOUT (MFS cash-out): Cash taken out of the customer’s account through a mobile financial services agent.
CARD_TXN (card payment): A payment with the customer’s card at a merchant, online or at a point of sale.
BILL_PAY (bill payment): A bill paid from the customer’s account (electricity, gas, ...).
SALARY_CREDIT (salary credit): Salary paid into the customer’s account.
REMITTANCE_IN (incoming remittance): Money sent into the customer’s account from abroad.
ANALYST_VERDICT (analyst verdict): The bank’s analysts’ verdict (FRAUD or LEGIT) on an earlier event.

EVENT FIELDS (read from the current event; a field the event does not have is missing)
event.type: The event type, one of the event types above.
event.amount: The amount in whole Taka (money events).
event.account_id: The customer’s own account at the bank (money events).
event.customer.id: The customer.
event.customer.segment: The customer’s segment: STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY or GENERAL.
event.customer.age_band: The customer’s age band: 18-25, 26-35, 36-45, 46-59 or 60+.
event.customer.account_age_days: Days since the customer’s account was opened.
event.customer.last_active_days: Days since the customer was last active before tonight.
event.customer.avg_monthly_out: The customer’s average monthly outgoing amount in Taka.
event.customer.home_geo: The customer’s usual city or district.
event.geo: Where this event was made (transfer, MFS cash-out, login).
event.device_id: The device used (transfer, login, password reset).
event.rail: The transfer rail: NPSB, BEFTN, RTGS or INTERNAL.
event.memo: Free text the customer wrote on a transfer or MFS cash-out; may be absent or null.
event.counterparty.account_id: The payee’s account (transfer).
event.counterparty.bank: The payee’s bank (transfer).
event.counterparty.name: The payee’s name (transfer).
event.counterparty.first_seen: The date this customer first paid this payee, or null if never (transfer).
event.agent_id: The MFS agent who paid the cash out.
event.card_id: The card used (card payment).
event.merchant.id: The merchant (card payment).
event.merchant.category: What the merchant sells, e.g. GROCERY (card payment).
event.merchant.country: The merchant’s country, e.g. BD (card payment).
event.entry_mode: How the card was used: ONLINE or POS.
event.biller_category: What kind of bill, e.g. ELECTRICITY (bill payment).
event.source: Who paid the salary (salary credit).
event.source_country: Where the remittance came from (incoming remittance).
event.success: Whether the login worked (login).
event.old_device_id: The device before the change (device change).
event.new_device_id: The device after the change (device change).
event.method: How the password was reset, e.g. SMS_OTP or CALL_CENTER (password reset).
event.beneficiary.account_id: The account saved as a payee (beneficiary add).
event.beneficiary.bank: The saved payee’s bank (beneficiary add).
event.beneficiary.name: The saved payee’s name (beneficiary add).
event.ref_seq: The seq of the earlier event the verdict is about (analyst verdict).
event.verdict: FRAUD or LEGIT (analyst verdict).

BUILT-IN FACTS
account.balance: What the customer could still spend from account_id just before this event. Money-out events only.
txn.hour: The hour a clock in Dhaka showed when the event happened, 0-23. Money-out events only.
txn.geo_is_home: Whether geo is exactly customer.home_geo. Money-out events that carry a geo; missing on the others.
txn.amount_pct_of_monthly_avg: floor(amount x 100 / max(1, avg_monthly_out)). Money-out events only.
counterparty.is_new: Whether this is a transfer to a payee this customer has never paid before: first_seen is null. Transfers only; missing on every other event.
counterparty.first_seen_days: How many days ago, counted on a calendar in Dhaka, the customer first paid this payee. Missing if first_seen is null. Transfers only.
counterparty.confirmed_fraud: Whether the bank’s analysts have confirmed this payee as a fraudster (a FRAUD verdict on an earlier transfer to it). Transfers only.
counterparty.mins_since_beneficiary_add: Full minutes that had passed, when this event happened, since this customer last added this payee as a beneficiary (beneficiary.account_id equal to counterparty.account_id). Missing if never. Transfers only.

FEATURES ({N} stands for one feature per listed window, e.g. f.out_count_{N}m with N = 10 is the keyword f.out_count_10m)
f.agents_90m: Number of different values of event.agent_id (values of different types differ) among the earlier MFS cash-outs (MFS_CASHOUT) of the same account (account_id), whose time is in the 90 minutes before this event (both ends of the window included). The current event also counts if it qualifies. 0 if none.
f.bills_20m: Number of earlier bill payments (BILL_PAY) of the same account (account_id), whose time is in the 20 minutes before this event (both ends of the window included). The current event does not count. 0 if none.
f.card_30m: Number of earlier card payments (CARD_TXN) of the same card (card_id), whose time is in the 30 minutes before this event (both ends of the window included). The current event does not count. 0 if none.
f.card_cnt_5m: Number of earlier card payments (CARD_TXN) of the same card (card_id), whose time is in the 5 minutes before this event (both ends of the window included). The current event does not count. 0 if none.
f.card_count_10m: Number of earlier card payments (CARD_TXN) of the same card (card_id), whose time is in the 10 minutes before this event (both ends of the window included). The current event does not count. 0 if none.
f.card_max_120m: Largest event.amount among the earlier card payments (CARD_TXN) of the same card (card_id), whose time is in the 120 minutes before this event (both ends of the window included). The current event also counts if it qualifies. Missing if none.
f.card_max_30m: Largest event.amount among the earlier card payments (CARD_TXN) of the same card (card_id), whose time is in the 30 minutes before this event (both ends of the window included). The current event does not count. Missing if none.
f.card_txn_15m: Number of earlier card payments (CARD_TXN) of the same card (card_id), whose time is in the 15 minutes before this event (both ends of the window included). The current event does not count. 0 if none.
f.cash_count_60m: Number of earlier MFS cash-outs (MFS_CASHOUT) of the same customer (customer.id), whose time is in the 60 minutes before this event (both ends of the window included). The current event does not count. 0 if none.
f.cash_max_45m: Largest event.amount among the earlier MFS cash-outs (MFS_CASHOUT) of the same account (account_id), whose time is in the 45 minutes before this event (both ends of the window included). The current event does not count. Missing if none.
f.cashouts_10m: Number of earlier MFS cash-outs (MFS_CASHOUT) of the same account (account_id), whose time is in the 10 minutes before this event (both ends of the window included). The current event does not count. 0 if none.
f.cp_senders_30m: Number of different values of event.account_id (values of different types differ) among the earlier transfers (TRANSFER) of the same payee account (counterparty.account_id), whose time is in the 30 minutes before this event (both ends of the window included). The current event also counts if it qualifies. 0 if none.
f.cust_amt_60m: Sum of event.amount over the earlier transfers or logins (TRANSFER, LOGIN) of the same customer (customer.id), whose time is in the 60 minutes before this event (both ends of the window included); events without event.amount are skipped. The current event does not count. 0 if none.
f.dev_big_60m: Number of earlier transfers or MFS cash-outs (TRANSFER, MFS_CASHOUT) of the same device (device_id) whose event.amount is at least 10000, whose time is in the 60 minutes before this event (both ends of the window included). The current event does not count. 0 if none.
f.dev_fail_30m: Number of earlier logins (LOGIN) of the same device (device_id) whose event.success equals false, whose time is in the 30 minutes before this event (both ends of the window included). The current event does not count. 0 if none.
f.dev_people_60m: Number of different values of event.customer.id (values of different types differ) among the earlier logins or transfers (LOGIN, TRANSFER) of the same device (device_id), whose time is in the 60 minutes before this event (both ends of the window included). The current event does not count. 0 if none.
f.devices_60m: Number of different values of event.device_id (values of different types differ) among the earlier logins (LOGIN) of the same customer (customer.id), whose time is in the 60 minutes before this event (both ends of the window included). The current event does not count. 0 if none.
f.failed_25m: Number of earlier logins (LOGIN) of the same customer (customer.id) whose event.success equals false, whose time is in the 25 minutes before this event (both ends of the window included). The current event does not count. 0 if none.
f.failed_logins_{N}m: Number of earlier logins (LOGIN) of the same customer (customer.id) whose event.success equals false, whose time is in the N minutes before this event (both ends of the window included). The current event does not count. 0 if none. N is 20, 30, 45 or 60; no other window is defined.
f.last_memo: The event.memo of the latest earlier event among the transfers (TRANSFER) of the same account (account_id). Missing if there is none, or if that event has no event.memo.
f.last_out_memo: The event.memo of the latest earlier event among the transfers or MFS cash-outs (TRANSFER, MFS_CASHOUT) of the same account (account_id). Missing if there is none, or if that event has no event.memo.
f.last_reset_method: The event.method of the latest earlier event among the password resets (PASSWORD_RESET) of the same customer (customer.id). Missing if there is none, or if that event has no event.method.
f.mins_since_device_change: Whole minutes, rounded down, from the latest earlier event among the device changes (DEVICE_CHANGE) of the same customer (customer.id) to this event. Missing if there is none.
f.mins_since_fail: Whole minutes, rounded down, from the latest earlier event among the logins (LOGIN) of the same customer (customer.id) whose event.success equals false to this event. Missing if there is none.
f.mins_since_login: Whole minutes, rounded down, from the latest earlier event among the logins (LOGIN) of the same customer (customer.id) whose event.success equals true to this event. Missing if there is none.
f.mins_since_out: Whole minutes, rounded down, from the latest earlier event among the transfers, MFS cash-outs, card payments or bill payments (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY) of the same account (account_id) to this event. Missing if there is none.
f.mins_since_reset: Whole minutes, rounded down, from the latest earlier event among the password resets (PASSWORD_RESET) of the same customer (customer.id) to this event. Missing if there is none.
f.mins_since_sim_swap: Whole minutes, rounded down, from the latest earlier event among the SIM swaps (SIM_SWAP) of the same customer (customer.id) to this event. Missing if there is none.
f.new_device: The event.new_device_id of the latest earlier event among the device changes (DEVICE_CHANGE) of the same customer (customer.id). Missing if there is none, or if that event has no event.new_device_id.
f.out_cnt_60m: Number of earlier transfers, MFS cash-outs, card payments or bill payments (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY) of the same account (account_id), whose time is in the 60 minutes before this event (both ends of the window included). The current event does not count. 0 if none.
f.out_count_{N}m: Number of earlier transfers, MFS cash-outs, card payments or bill payments (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY) of the same account (account_id), whose time is in the N minutes before this event (both ends of the window included). The current event does not count. 0 if none. N is 10, 15, 20, 25 or 30; no other window is defined.
f.out_new_sum_90m: Sum of event.amount over the earlier transfers (TRANSFER) of the same account (account_id) whose event.counterparty.first_seen is missing or null, whose time is in the 90 minutes before this event (both ends of the window included); events without event.amount are skipped. The current event does not count. 0 if none.
f.out_sum_30m_inc: Sum of event.amount over the earlier transfers, MFS cash-outs, card payments or bill payments (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY) of the same account (account_id), whose time is in the 30 minutes before this event (both ends of the window included); events without event.amount are skipped. The current event also counts if it qualifies. 0 if none.
f.out_sum_{N}m: Sum of event.amount over the earlier transfers, MFS cash-outs, card payments or bill payments (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY) of the same account (account_id), whose time is in the N minutes before this event (both ends of the window included); events without event.amount are skipped. The current event does not count. 0 if none. N is 15, 30, 60 or 90; no other window is defined.
f.payers_60m: Number of different values of event.account_id (values of different types differ) among the earlier transfers (TRANSFER) of the same payee account (counterparty.account_id), whose time is in the 60 minutes before this event (both ends of the window included). The current event does not count. 0 if none.
f.senders_15m: Number of different values of event.account_id (values of different types differ) among the earlier transfers (TRANSFER) of the same payee account (counterparty.account_id), whose time is in the 15 minutes before this event (both ends of the window included). The current event also counts if it qualifies. 0 if none.
f.senders_to_cp_60m: Number of different values of event.account_id (values of different types differ) among the earlier transfers (TRANSFER) of the same payee account (counterparty.account_id), whose time is in the 60 minutes before this event (both ends of the window included). The current event also counts if it qualifies. 0 if none.
f.small_card_10m: Number of earlier card payments (CARD_TXN) of the same card (card_id) whose event.amount is at most 100, whose time is in the 10 minutes before this event (both ends of the window included). The current event does not count. 0 if none.
f.tr_max_60m: Largest event.amount among the earlier transfers (TRANSFER) of the same account (account_id), whose time is in the 60 minutes before this event (both ends of the window included). The current event does not count. Missing if none.

OUTCOME WORDS (keyword: said as)
APPROVE: “approve”
HOLD: “hold”
DECLINE: “decline”
ACCOUNT_TAKEOVER: “account takeover”
MULE_ACTIVITY: “mule activity”
SOCIAL_ENGINEERING_SCAM: “social engineering scam”
CARD_TESTING: “card testing”
DORMANT_REACTIVATION: “dormant reactivation”
NONE: “no fraud reason”
freeze: “freeze the account”
stop: “don’t check any further rules”
continue: “keep checking the rest”"""
