"""Operator-facing text of the Telegram console, by operator language (Stage 22c).

English is the default and keeps the console's text exactly as before. Ukrainian (``uk``) is a
complete translation of every message, menu, button, status, reason and error. Technical codes
(reasons, blockers, statuses) are kept in brackets after their Ukrainian name, so an operator can
quote them; codes without a name are shown as they are. Customer text and drafts are never part
of this catalog: they are shown as written (and, separately, as a labelled machine translation).
"""

import re
from collections.abc import Iterable

OPERATOR_LOCALES = ("en", "uk")

EN: dict[str, str] = {
    # Access and errors
    "not_permitted_here": "Not permitted here.",
    "not_authorized": "Not authorized.",
    "not_authorized_ack": "Not authorized",
    "view_only": "View-only operator: action not permitted.",
    "unknown_action": "Unknown action.",
    "could_not_complete_popup": "Could not complete. Check /queue before trying again.",
    "could_not_complete_ack": "Could not complete",
    "could_not_complete": "This could not be completed. Check /queue for the current state before trying again.",
    "changed": "This item changed since the card was sent. A fresh card will follow if it still needs you.",
    "changed_ack": "Changed meanwhile",
    "already_handled": "Already handled.",
    "already_handled_ack": "Already handled",
    "not_allowed": "Not allowed now ({codes}).",
    "not_allowed_ack": "Not allowed now",
    "not_found": "Not found.",
    "not_found_ack": "Not found",
    "already_decided": "Already {decision} by {actor}.",
    "decision_approved": "approved",
    "decision_rejected": "rejected",
    # Commands
    "help": ("Commands:\n/queue - items that need you (first page)\n/status - provider status\n/help - this help\n\n"
             "Review cards arrive here; buttons act through the normal operator commands and are re-checked first."),
    "authorized_as": "You are authorized as {role}.\n\n",
    "role_operator": "an operator",
    "role_view_only": "a view-only operator (you can read, not decide)",
    "unknown_command": "Unknown command. ",
    "queue_empty": "Nothing needs you right now.",
    "queue_head": "{total} item(s) need you. First {page}:",
    "queue_item": "- {label} (lead {lead})",
    "queue_more": "... and {more} more.",
    # Card
    "lead_line": "Lead {lead} - {stage}, {status}",
    "contact": "Contact: {email}",
    "contact_visitor": "Contact: anonymous website visitor",
    "why": "Why: ",
    "blocking": "Blocking: ",
    "channel": "Channel: {channel}",
    "visitor_says": "Visitor says (unverified): {claim}",
    "customer_wrote": "Customer wrote (untrusted):",
    "kind_first_touch": "first touch",
    "draft_heading_website": "Draft {kind} (no subject on the website):",
    "draft_heading": "Draft {kind} - subject: {subject}",
    "no_evidence_note": "Note: this draft cites no approved knowledge. Check every factual statement.",
    "approval_blocked": "Approval blocked now: ",
    "reasons": "Reasons: ",
    "detail": "Detail: {detail}",
    "still_missing": "Still missing: ",
    "all_known": "All required facts are known.",
    # Buttons
    "btn_approve": "Approve",
    "btn_reject": "Reject",
    "btn_resolve_no_action": "Resolve: no action",
    "btn_resolve_replied": "Resolve: I replied",
    "btn_take_ownership": "Take ownership",
    "btn_approve_qualification": "Approve qualification",
    "btn_create_opportunity": "Create opportunity",
    "btn_approve_proposal": "Approve proposal",
    "btn_mark_presented": "Mark presented",
    "btn_confirm_acceptance": "Confirm acceptance",
    "btn_proposal_declined": "Proposal declined",
    "btn_approve_term": "Approve term",
    "btn_reject_term": "Reject term",
    "btn_acknowledge_objection": "Acknowledge objection",
    "btn_dismiss_signal": "Not a decision: dismiss",
    "btn_won": "Won…",
    "btn_lost": "Lost…",
    "btn_dnc": "Do not contact…",
    "btn_confirm": "Confirm",
    "btn_cancel": "Cancel",
    "btn_back": "Back",
    "btn_full_customer_original": "Full customer message",
    "btn_full_customer_translation": "Full translation of the message",
    "btn_full_draft_original": "Full draft",
    "btn_full_draft_translation": "Full translation of the draft",
    # Decisions and pickers
    "why_reject": "Why is the draft rejected?",
    "choose_reason": "Choose a reason",
    "draft_approved": "Draft approved. It is sent only by the normal dispatch step.",
    "approved_ack": "Approved",
    "draft_rejected": "Draft rejected ({reason}).",
    "rejected_ack": "Rejected",
    "escalation_resolved": "Escalation resolved ({disposition}).",
    "resolved_ack": "Resolved",
    "owned": "You own this lead now: automation for it stopped.",
    "owned_ack": "Owned",
    "qualification_approved": "Qualification approved.",
    "opportunity_created": "Opportunity created. Prepare the proposal in the operator console.",
    "created_ack": "Created",
    "proposal_approved": "Proposal approved (terms and totals are now frozen).",
    "proposal_presented": "Proposal marked as presented.",
    "presented_ack": "Presented",
    "acceptance_confirmed": "Acceptance confirmed. The lead is NOT won yet: that is a separate decision.",
    "confirmed_ack": "Confirmed",
    "proposal_declined": "Proposal marked as declined.",
    "declined_ack": "Declined",
    "term_approved": "Term request approved.",
    "term_rejected": "Term request rejected.",
    "objection_acknowledged": "Objection acknowledged.",
    "acknowledged_ack": "Acknowledged",
    "signal_dismissed": "Signal dismissed (not a customer decision).",
    "dismissed_ack": "Dismissed",
    "why_lost": "Why is the lead lost?",
    "confirm_won": "mark this lead WON",
    "confirm_lost": "mark this lead LOST ({reason})",
    "confirm_dnc": "put this contact on DO NOT CONTACT",
    "please_confirm": "Please confirm: {what}? This cannot be undone from here. Valid for 5 minutes.",
    "confirm_ack": "Confirm?",
    "card_closed_back": "This card is closed.",
    "back_ack": "Back",
    "confirmation_not_yours": "This confirmation is not yours or does not exist.",
    "not_permitted_ack": "Not permitted",
    "cancelled": "Cancelled. Nothing changed.",
    "cancelled_ack": "Cancelled",
    "expired": "This confirmation expired. Start again from a fresh card.",
    "expired_ack": "Expired",
    "done_won": "Lead marked WON.",
    "done_lost": "Lead marked LOST ({reason}).",
    "done_dnc": "Contact is on do-not-contact; automation for it stopped.",
    "done_ack": "Done",
    "status_approved": "APPROVED",
    "status_rejected": "REJECTED",
    "status_won": "WON",
    "status_lost": "LOST",
    "status_dnc": "DO NOT CONTACT",
    "decided_by": "{status} — by {operator}\n{text}",
    "closed": "[{note}] This card is closed.",
    # Status
    "status_runtime": "Runtime: {state}, mode {mode}",
    "status_capabilities": "Capabilities: ",
    "status_enrichment": "AI enrichment: {waiting} waiting to retry, {failed} failed (need an operator)",
    "status_website": ("Website: {waiting} messages waiting, {failed} failed (need an operator), "
                       "{unknown} deliveries unknown (check the website)"),
    "status_translations": "Translations: {pending} pending, {ready} ready, {failed} unavailable",
    # Translation (shown only when the operator language needs it)
    "tr_customer_heading": "Customer wrote — machine translation (checked automatically; decide on the original):",
    "tr_customer_original": "Customer's original (authoritative, untrusted):",
    "tr_customer_same_language": "Customer wrote (untrusted):",
    "tr_draft_translation": "Machine translation of the draft (checked automatically):",
    "tr_draft_template": "Approved template in your language (not a machine translation):",
    "tr_draft_original": "Draft original — exactly this text is sent:",
    "tr_pending": "Translation in progress… The original follows.",
    "tr_failed": "Translation unavailable: {reason}. The original follows.",
    "full_header": "{what} (lead {lead}), part {part}/{parts}:",
    "full_customer_original": "Full customer message",
    "full_customer_translation": "Machine translation of the customer message (checked automatically; decide on the original)",
    "full_draft_original": "Full draft (exactly this text is sent)",
    "full_draft_translation": "Machine translation of the draft (checked automatically; the original is sent)",
    "full_sent_ack": "Sent below",
    "full_unavailable_ack": "Translation not available",
    "approval_blocked_translation": "Approval is blocked until the translation is verified: {reason}.",
    "approval_needs_translation": ("Approval is blocked until the translation is verified: {reason}. "
                                   "The original is on the card; rejecting is possible now."),
    "translation_unverified_ack": "Translation not verified",
}

UK: dict[str, str] = {
    "not_permitted_here": "Тут це не дозволено.",
    "not_authorized": "Немає доступу.",
    "not_authorized_ack": "Немає доступу",
    "view_only": "Оператор лише для перегляду: дію не дозволено.",
    "unknown_action": "Невідома дія.",
    "could_not_complete_popup": "Не вдалося виконати. Перевірте /queue, перш ніж спробувати ще раз.",
    "could_not_complete_ack": "Не вдалося виконати",
    "could_not_complete": "Не вдалося виконати. Перевірте поточний стан у /queue, перш ніж спробувати ще раз.",
    "changed": "Відколи надіслано картку, цей елемент змінився. Якщо він досі потребує вас, надійде нова картка.",
    "changed_ack": "Тим часом змінено",
    "already_handled": "Уже опрацьовано.",
    "already_handled_ack": "Уже опрацьовано",
    "not_allowed": "Зараз не дозволено ({codes}).",
    "not_allowed_ack": "Зараз не дозволено",
    "not_found": "Не знайдено.",
    "not_found_ack": "Не знайдено",
    "already_decided": "Уже {decision}: {actor}.",
    "decision_approved": "схвалено",
    "decision_rejected": "відхилено",
    "help": ("Команди:\n/queue — що потребує вашої уваги (перша сторінка)\n/status — стан провайдерів\n/help — ця довідка\n\n"
             "Картки на перевірку надходять сюди; кнопки виконують звичайні команди оператора, і кожну дію спершу "
             "перевіряють повторно."),
    "authorized_as": "Ви маєте доступ як {role}.\n\n",
    "role_operator": "оператор",
    "role_view_only": "оператор лише для перегляду (можна читати, але не ухвалювати рішення)",
    "unknown_command": "Невідома команда. ",
    "queue_empty": "Зараз нічого не потребує вашої уваги.",
    "queue_head": "Потребують вашої уваги: {total}. Перші {page}:",
    "queue_item": "- {label} (лід {lead})",
    "queue_more": "... і ще {more}.",
    "lead_line": "Лід {lead} — {stage}, {status}",
    "contact": "Контакт: {email}",
    "contact_visitor": "Контакт: анонімний відвідувач сайту",
    "why": "Чому: ",
    "blocking": "Блокує: ",
    "channel": "Канал: {channel}",
    "visitor_says": "Відвідувач указав (не перевірено): {claim}",
    "customer_wrote": "Клієнт написав (неперевірений текст):",
    "kind_first_touch": "перший лист",
    "draft_heading_website": "Чернетка: {kind} (на сайті без теми):",
    "draft_heading": "Чернетка: {kind} — тема: {subject}",
    "no_evidence_note": "Увага: ця чернетка не спирається на затверджені знання. Перевірте кожне фактичне твердження.",
    "approval_blocked": "Схвалення зараз заблоковано: ",
    "reasons": "Причини: ",
    "detail": "Деталі: {detail}",
    "still_missing": "Ще бракує: ",
    "all_known": "Усі обов’язкові дані відомі.",
    "btn_approve": "Схвалити оригінал",
    "btn_reject": "Відхилити",
    "btn_resolve_no_action": "Закрити: без дій",
    "btn_resolve_replied": "Закрити: я відповів",
    "btn_take_ownership": "Взяти ліда на себе",
    "btn_approve_qualification": "Схвалити кваліфікацію",
    "btn_create_opportunity": "Створити угоду",
    "btn_approve_proposal": "Схвалити пропозицію",
    "btn_mark_presented": "Позначити як представлену",
    "btn_confirm_acceptance": "Підтвердити згоду",
    "btn_proposal_declined": "Пропозицію відхилено",
    "btn_approve_term": "Схвалити умову",
    "btn_reject_term": "Відхилити умову",
    "btn_acknowledge_objection": "Прийняти заперечення до уваги",
    "btn_dismiss_signal": "Це не рішення: відхилити сигнал",
    "btn_won": "Виграно…",
    "btn_lost": "Програно…",
    "btn_dnc": "Не контактувати…",
    "btn_confirm": "Підтвердити",
    "btn_cancel": "Скасувати",
    "btn_back": "Назад",
    "btn_full_customer_original": "Повний оригінал листа",
    "btn_full_customer_translation": "Повний переклад листа",
    "btn_full_draft_original": "Повна чернетка (оригінал)",
    "btn_full_draft_translation": "Повний переклад чернетки",
    "why_reject": "Чому чернетку відхилено?",
    "choose_reason": "Оберіть причину",
    "draft_approved": "Чернетку схвалено. Її буде надіслано лише звичайним кроком відправлення.",
    "approved_ack": "Схвалено",
    "draft_rejected": "Чернетку відхилено ({reason}).",
    "rejected_ack": "Відхилено",
    "escalation_resolved": "Ескалацію закрито ({disposition}).",
    "resolved_ack": "Закрито",
    "owned": "Тепер цей лід ведете ви: автоматизацію для нього зупинено.",
    "owned_ack": "Взято",
    "qualification_approved": "Кваліфікацію схвалено.",
    "opportunity_created": "Угоду створено. Підготуйте пропозицію в консолі оператора.",
    "created_ack": "Створено",
    "proposal_approved": "Пропозицію схвалено (умови й суми тепер зафіксовано).",
    "proposal_presented": "Пропозицію позначено як представлену.",
    "presented_ack": "Представлено",
    "acceptance_confirmed": "Згоду підтверджено. Лід ще НЕ виграно: це окреме рішення.",
    "confirmed_ack": "Підтверджено",
    "proposal_declined": "Пропозицію позначено як відхилену.",
    "declined_ack": "Відхилено",
    "term_approved": "Запит щодо умови схвалено.",
    "term_rejected": "Запит щодо умови відхилено.",
    "objection_acknowledged": "Заперечення взято до уваги.",
    "acknowledged_ack": "Взято до уваги",
    "signal_dismissed": "Сигнал відхилено (це не рішення клієнта).",
    "dismissed_ack": "Відхилено",
    "why_lost": "Чому лід програно?",
    "confirm_won": "позначити цього ліда як ВИГРАНИЙ",
    "confirm_lost": "позначити цього ліда як ПРОГРАНИЙ ({reason})",
    "confirm_dnc": "внести цей контакт до списку «НЕ КОНТАКТУВАТИ»",
    "please_confirm": "Підтвердіть: {what}? Тут це не можна буде скасувати. Діє 5 хвилин.",
    "confirm_ack": "Підтвердити?",
    "card_closed_back": "Цю картку закрито.",
    "back_ack": "Назад",
    "confirmation_not_yours": "Це підтвердження не ваше або не існує.",
    "not_permitted_ack": "Не дозволено",
    "cancelled": "Скасовано. Нічого не змінилося.",
    "cancelled_ack": "Скасовано",
    "expired": "Термін дії підтвердження минув. Почніть знову з нової картки.",
    "expired_ack": "Термін минув",
    "done_won": "Ліда позначено як ВИГРАНИЙ.",
    "done_lost": "Ліда позначено як ПРОГРАНИЙ ({reason}).",
    "done_dnc": "Контакт у списку «не контактувати»; автоматизацію для нього зупинено.",
    "done_ack": "Виконано",
    "status_approved": "СХВАЛЕНО",
    "status_rejected": "ВІДХИЛЕНО",
    "status_won": "ВИГРАНО",
    "status_lost": "ПРОГРАНО",
    "status_dnc": "НЕ КОНТАКТУВАТИ",
    "decided_by": "{status} — оператор {operator}\n{text}",
    "closed": "[{note}] Цю картку закрито.",
    "status_runtime": "Система: {state}, режим {mode}",
    "status_capabilities": "Можливості: ",
    "status_enrichment": "Обробка ШІ: {waiting} очікують повтору, {failed} не вдалося (потрібен оператор)",
    "status_website": ("Сайт: {waiting} повідомлень очікують, {failed} не вдалося (потрібен оператор), "
                       "{unknown} доставок невідомо (перевірте сайт)"),
    "status_translations": "Переклади: {pending} очікують, {ready} готові, {failed} недоступні",
    "tr_customer_heading": "Клієнт написав — машинний переклад (перевірено автоматично; рішення ухвалюйте за оригіналом):",
    "tr_customer_original": "Оригінал клієнта (автентичний, неперевірений текст):",
    "tr_customer_same_language": "Клієнт написав (неперевірений текст):",
    "tr_draft_translation": "Машинний переклад чернетки (перевірено автоматично):",
    "tr_draft_template": "Затверджений український шаблон (не машинний переклад):",
    "tr_draft_original": "Оригінал чернетки — надіслано буде саме цей текст:",
    "tr_pending": "Переклад готується… Нижче — оригінал.",
    "tr_failed": "Переклад недоступний: {reason}. Нижче — оригінал.",
    "full_header": "{what} (лід {lead}), частина {part}/{parts}:",
    "full_customer_original": "Повний оригінал листа клієнта",
    "full_customer_translation": "Машинний переклад листа клієнта (перевірено автоматично; рішення ухвалюйте за оригіналом)",
    "full_draft_original": "Повна чернетка (надіслано буде саме цей текст)",
    "full_draft_translation": "Машинний переклад чернетки (перевірено автоматично; надіслано буде оригінал)",
    "full_sent_ack": "Надіслано нижче",
    "full_unavailable_ack": "Переклад недоступний",
    "approval_blocked_translation": "Схвалення заблоковано, доки переклад не перевірено: {reason}.",
    "approval_needs_translation": ("Схвалення заблоковано, доки переклад не перевірено: {reason}. "
                                   "Оригінал — на картці; відхилити можна вже зараз."),
    "translation_unverified_ack": "Переклад не перевірено",
}

# English titles of the card for each action (unchanged); any other action: its code, title-cased.
EN_ACTIONS = {
    "REVIEW_REPLY_DRAFT": "Reply draft to review", "REVIEW_CAMPAIGN_DRAFT": "Campaign draft to review",
    "ESCALATION_REVIEW": "Escalation to review", "REVIEW_QUALIFICATION": "Qualification to review",
    "CREATE_OPPORTUNITY": "Qualified: create the opportunity?", "PREPARE_PROPOSAL": "Proposal to prepare",
    "REVIEW_PROPOSAL": "Proposal to approve", "REVISE_PROPOSAL": "Proposal needs a revision",
    "PRESENT_PROPOSAL": "Approved proposal: presented?", "REVIEW_TERM_REQUEST": "Customer term request",
    "HANDLE_OBJECTION": "Customer objection", "CONFIRM_ACCEPTANCE": "Customer acceptance signal",
    "MARK_WON": "Accepted proposal: mark the lead WON?", "DECIDE_LOSS": "Loss decision needed",
    "WAIT_FOR_OPERATOR": "Waiting for an operator", "RESPOND_TO_CUSTOMER": "Customer wrote; nothing drafted",
    "QUALIFY_LEAD": "Qualification facts missing", "RECONCILE_DISPATCH": "Dispatch recovery needs attention",
}
UK_ACTIONS = {
    "NO_ACTION": "Дій не потрібно", "NO_AUTOMATION": "Автоматизацію вимкнено", "WAIT_FOR_CUSTOMER": "Очікуємо клієнта",
    "WAIT_FOR_OPERATOR": "Очікуємо оператора", "RECONCILE_DISPATCH": "Відправлення потребує перевірки",
    "PREPARE_CAMPAIGN_TOUCH": "Підготувати лист кампанії", "COMPLETE_CAMPAIGN_SEQUENCE": "Завершити послідовність кампанії",
    "REVIEW_CAMPAIGN_DRAFT": "Чернетка кампанії на перевірку", "REVIEW_REPLY_DRAFT": "Чернетка відповіді на перевірку",
    "SEND_APPROVED_MESSAGE": "Надіслати схвалений лист", "PROCESS_FOLLOW_UP": "Обробити нагадування",
    "RESPOND_TO_CUSTOMER": "Клієнт написав; чернетки немає", "QUALIFY_LEAD": "Бракує даних для кваліфікації",
    "REVIEW_QUALIFICATION": "Кваліфікація на перевірку", "CREATE_OPPORTUNITY": "Кваліфіковано: створити угоду?",
    "PREPARE_PROPOSAL": "Підготувати пропозицію", "REVIEW_PROPOSAL": "Пропозиція на схвалення",
    "REVISE_PROPOSAL": "Пропозицію потрібно переглянути", "PRESENT_PROPOSAL": "Схвалену пропозицію представлено?",
    "REVIEW_TERM_REQUEST": "Запит клієнта щодо умов", "HANDLE_OBJECTION": "Заперечення клієнта",
    "CONFIRM_ACCEPTANCE": "Сигнал згоди клієнта", "MARK_WON": "Пропозицію прийнято: позначити ліда як ВИГРАНИЙ?",
    "DECIDE_LOSS": "Потрібне рішення щодо програшу", "ESCALATION_REVIEW": "Ескалація на перевірку",
}

# Ukrainian names of every technical code an operator can see. A code is shown as "Назва (CODE)".
UK_CODES: dict[str, str] = {
    # Lead stage and status
    "NEW": "Новий", "CONTACTED": "Контакт встановлено", "ENGAGED": "Залучений", "INTERESTED": "Зацікавлений",
    "MEETING_REQUESTED": "Запит на зустріч", "QUALIFYING": "Кваліфікація", "QUALIFIED": "Кваліфікований",
    "OPPORTUNITY": "Угода", "NEGOTIATION": "Переговори", "CLOSED": "Закритий",
    "AUTOMATED": "Автоматизація", "ON_HOLD": "Призупинено", "OPERATOR_OWNED": "Веде оператор",
    # Escalation reasons
    "KNOWLEDGE_INSUFFICIENT": "Недостатньо затверджених знань", "KNOWLEDGE_PARTIAL_REVIEW": "Знання покривають питання частково",
    "KNOWLEDGE_CONFLICTING": "Суперечливі знання", "KNOWLEDGE_STALE": "Застарілі знання",
    "KNOWLEDGE_NOT_APPROVED": "Знання не затверджені", "PRICING_OR_COMMERCIAL": "Ціни або комерційні умови",
    "LEGAL_OR_COMPLAINT": "Юридичне питання або скарга", "COMPETITOR_CLAIM": "Твердження про конкурента",
    "CLAIM_CHECK_FAILED": "Перевірку тверджень не пройдено", "POLICY_VIOLATION": "Порушення правил",
    "LOW_CONFIDENCE": "Низька впевненість", "SENSITIVE_TONE": "Чутливий тон",
    "INJECTION_SUSPECTED": "Підозра на маніпуляцію інструкціями",
    "SUPPRESSED_SENDER_INBOUND": "Лист від контакту зі списку «не контактувати»", "MEETING_REQUEST": "Запит на зустріч",
    "LLM_FAILURE": "Збій мовної моделі", "OPERATOR_REQUESTED": "Запит оператора", "CLASSIFIER_FAILURE": "Збій класифікації",
    "SUFFICIENCY_FAILURE": "Збій оцінки достатності знань", "COMPOSER_FAILURE": "Збій складання відповіді",
    "KNOWLEDGE_RETRIEVAL_FAILURE": "Збій пошуку знань", "CONTRACT_VIOLATION": "Відповідь моделі порушує правила",
    "UNCLEAR_INTENT": "Незрозумілий намір", "NON_SALES": "Не стосується продажів", "REFERRAL": "Перенаправлення до іншої особи",
    "NO_ANSWERABLE_QUESTIONS": "Немає питань, на які можна відповісти", "INVALID_LEAD_TRANSITION": "Недопустимий перехід етапу ліда",
    "AMBIGUOUS_THREAD": "Неоднозначний ланцюжок листів", "AMBIGUOUS_LEAD": "Неоднозначний лід",
    "UNSUPPORTED_CONTENT": "Непідтримуваний вміст", "UNASSESSED_QUESTIONS": "Не всі питання оцінено",
    "UNVERIFIED_THREAD_REFERENCE": "Неперевірене посилання на ланцюжок", "STALE_ANALYSIS": "Застарілий аналіз",
    "QUESTION_NORMALIZATION_FAILURE": "Збій переформулювання питань", "REPLY_LANGUAGE_MISMATCH": "Мова відповіді не збігається",
    "LANGUAGE_UNCERTAIN": "Мову клієнта не визначено", "INTERNAL_ERROR": "Внутрішня помилка",
    # Escalation details (language)
    "UNSUPPORTED_LANGUAGE": "Непідтримувана мова", "CUSTOMER_TEXT": "Текст клієнта не підтверджує мову",
    "LANGUAGE_UNDETERMINED": "Мову не вдалося визначити", "MIXED_LANGUAGE": "Змішані мови", "MIXED_SCRIPT": "Змішані алфавіти",
    "NO_CUSTOMER_TEXT": "Немає власного тексту клієнта", "EXPECTED_CYRILLIC_SCRIPT": "Очікувалася кирилиця",
    "EXPECTED_LATIN_SCRIPT": "Очікувалася латиниця", "RUSSIAN_INSTEAD_OF_UKRAINIAN": "Російська замість української",
    "UKRAINIAN_INSTEAD_OF_RUSSIAN": "Українська замість російської", "ENGLISH_INSTEAD_OF_DANISH": "Англійська замість данської",
    "DANISH_INSTEAD_OF_ENGLISH": "Данська замість англійської", "NOT_ESTABLISHED": "Мову клієнта не встановлено",
    "CUSTOMER_TEXT_UNCERTAIN": "Мова тексту клієнта невизначена", "NOT_CONFIGURED": "Мову не налаштовано",
    "CONFLICTING_LANGUAGE": "Мови не збігаються", "NO_CUSTOMER_MESSAGE": "Немає листа клієнта",
    # Resolutions, kinds, channels
    "DRAFT_APPROVED": "Чернетку схвалено", "DRAFT_REJECTED": "Чернетку відхилено", "OPERATOR_REPLIED": "Оператор відповів",
    "TAKEN_OVER": "Оператор узяв ліда", "NO_ACTION": "Без дій",
    "FIRST_TOUCH": "перший лист", "FOLLOW_UP": "нагадування", "REPLY": "відповідь",
    "EMAIL": "Електронна пошта", "WEBSITE": "Сайт",
    # Lost and reject reasons
    "CUSTOMER_DECLINED": "Клієнт відмовився", "CHOSE_COMPETITOR": "Обрав конкурента", "NO_BUDGET": "Немає бюджету",
    "NO_DECISION": "Рішення не ухвалено", "NO_RESPONSE": "Немає відповіді", "TIMING": "Невдалий час",
    "OTHER_OPERATOR_DECISION": "Інше рішення оператора",
    "INACCURATE": "Неточна", "INCOMPLETE": "Неповна", "WRONG_TONE": "Невідповідний тон", "NOT_APPROPRIATE": "Недоречна",
    "OPERATOR_WILL_REPLY": "Оператор відповість сам", "OTHER": "Інше",
    # Execution blockers
    "DNC": "Не контактувати", "LEAD_CLOSED": "Лід закрито", "UNRESOLVED_DISPATCH": "Невідомий результат відправлення",
    "DISPATCH_ACCEPTANCE_CONFLICT": "Суперечливе підтвердження відправлення", "ESCALATION_OPEN": "Відкрита ескалація",
    "LEAD_ON_HOLD": "Лід призупинено", "OPERATOR_REVIEW_REQUIRED": "Потрібна перевірка оператора",
    "WAITING_FOR_CUSTOMER": "Очікуємо клієнта", "CAMPAIGN_PRE_REPLY_OWNERSHIP": "До відповіді контакт веде кампанія",
    "CAMPAIGN_NOT_ACTIVE": "Кампанія неактивна", "CONVERSATION_PAUSED": "Розмову призупинено",
    "NO_ACTIVE_CONVERSATION": "Немає активної розмови", "WORK_IN_PROGRESS": "Робота триває", "NOT_DUE": "Ще не час",
    "QUALIFICATION_INCOMPLETE": "Кваліфікація неповна", "QUALIFICATION_CONFLICT": "Суперечність у кваліфікації",
    "OPPORTUNITY_REQUIRED": "Потрібна угода", "COMMERCIAL_INPUT_MISSING": "Бракує комерційних даних",
    "TERM_REQUEST_OPEN": "Відкритий запит щодо умов", "OBJECTION_OPEN": "Відкрите заперечення",
    "PROPOSAL_REVIEW_REQUIRED": "Потрібне схвалення пропозиції", "PROPOSAL_NOT_PRESENTED": "Пропозицію не представлено",
    "PROPOSAL_REVISION_REQUIRED": "Пропозицію потрібно переглянути",
    "ACCEPTANCE_REQUIRES_OPERATOR": "Згода потребує рішення оператора",
    "DECLINE_REQUIRES_OPERATOR": "Відмова потребує рішення оператора", "KILL_SWITCH_ACTIVE": "Аварійне вимкнення активне",
    "SEND_BLOCKED_BY_POLICY": "Відправлення заблоковано правилами", "PROVIDER_CAPABILITY_MISSING": "Немає потрібного провайдера",
    "LLM_CAPABILITY_MISSING": "Мовна модель недоступна",
    # Approval and command blockers
    "DRAFT_VERSION_CHANGED": "Чернетку змінено", "DRAFT_IDENTITY_MISMATCH": "Чернетка не та",
    "DRAFT_CONTENT_CHANGED": "Вміст чернетки змінено", "DRAFT_INTEGRITY_FAILED": "Порушено цілісність чернетки",
    "UNSAFE_CHANNEL_CONTENT": "Небезпечний вміст для каналу", "DRAFT_NOT_REVIEWABLE": "Чернетка недоступна для перевірки",
    "DRAFT_CONTEXT_MISSING": "Бракує контексту чернетки", "LEAD_VERSION_CHANGED": "Ліда змінено", "LEAD_MISSING": "Ліда немає",
    "LEAD_ASSOCIATION_CHANGED": "Прив’язку ліда змінено", "LEAD_ALREADY_OWNED": "Ліда вже веде оператор",
    "LEAD_NOT_OWNED": "Ліда не взято оператором", "CONTACT_SUPPRESSED": "Контакт у списку «не контактувати»",
    "CAMPAIGN_INACTIVE": "Кампанія неактивна", "EVIDENCE_UNUSABLE": "Джерела знань непридатні",
    "NEWER_INBOUND_MESSAGE": "Є новіший лист клієнта", "ESCALATION_VERSION_CHANGED": "Ескалацію змінено",
    "ESCALATION_NOT_OPEN": "Ескалація не відкрита", "DISPOSITION_REQUIRES_DRAFT_COMMAND": "Рішення потребує дії з чернеткою",
    "CONVERSATION_VERSION_CHANGED": "Розмову змінено", "CONVERSATION_ENDED": "Розмову завершено",
    "CONVERSATION_ALREADY_PAUSED": "Розмову вже призупинено", "CONVERSATION_NOT_RESUMABLE": "Розмову не можна відновити",
    "NO_FOLLOW_UP_TO_CANCEL": "Немає нагадування для скасування", "CAMPAIGN_MEMBER_NOT_READY": "Учасник кампанії не готовий",
    "CONVERSATION_ACTIVE": "Розмова активна", "OTHER_OUTBOUND_OUTSTANDING": "Є інший неопрацьований вихідний лист",
    "CONTACT_ADDRESS_INVALID": "Недійсна адреса контакту", "CAMPAIGN_VERSION_CHANGED": "Кампанію змінено",
    "CAMPAIGN_STATE_INVALID": "Недопустимий стан кампанії", "CAMPAIGN_HAS_ACTIVE_MEMBERS": "У кампанії є активні учасники",
    "MEMBER_VERSION_CHANGED": "Учасника змінено", "MEMBER_ENDED": "Участь завершено", "TRANSITION_NOT_ALLOWED": "Перехід не дозволено",
    "QUALIFICATION_VERSION_CHANGED": "Кваліфікацію змінено", "QUALIFICATION_NOT_STARTED": "Кваліфікацію не розпочато",
    "QUALIFICATION_NOT_READY": "Кваліфікація не готова", "QUALIFICATION_DECIDED": "Рішення щодо кваліфікації вже ухвалено",
    "QUALIFICATION_CONFLICT_OPEN": "Відкрита суперечність у кваліфікації", "QUALIFICATION_FIELD_UNKNOWN": "Невідоме поле кваліфікації",
    "CONFLICT_NOT_OPEN": "Суперечність не відкрита", "OPPORTUNITY_EXISTS": "Угода вже існує",
    "OPPORTUNITY_VERSION_CHANGED": "Угоду змінено", "OPPORTUNITY_NOT_ACTIVE": "Угода неактивна", "OPPORTUNITY_ACTIVE": "Угода активна",
    "NOT_REOPENABLE": "Не можна відкрити повторно", "REOPEN_TARGET_NOT_ALLOWED": "Недопустимий етап для повторного відкриття",
    "OPPORTUNITY_NOT_OPEN": "Угода не відкрита", "QUALIFICATION_NOT_APPROVED": "Кваліфікацію не схвалено",
    "PROPOSAL_EXISTS": "Пропозиція вже існує", "REVISION_VERSION_CHANGED": "Редакцію змінено",
    "REVISION_NOT_EDITABLE": "Редакцію не можна змінювати", "REVISION_NOT_CURRENT": "Редакція не поточна",
    "REVISION_STATUS_INVALID": "Недопустимий стан редакції", "PROPOSAL_NOT_READY": "Пропозиція не готова",
    "CURRENCY_NOT_ALLOWED": "Валюта не дозволена", "CURRENCY_MISMATCH": "Валюти не збігаються",
    "TERM_VALUE_INVALID": "Недійсне значення умови", "TERM_VERSION_CHANGED": "Умову змінено",
    "DISCOUNT_NOT_ALLOWED": "Знижка не дозволена", "DISCOUNT_ABOVE_LIMIT": "Знижка перевищує ліміт",
    "REQUEST_VERSION_CHANGED": "Запит змінено", "REQUEST_NOT_OPEN": "Запит не відкритий",
    "OBJECTION_VERSION_CHANGED": "Заперечення змінено", "OBJECTION_NOT_OPEN": "Заперечення не відкрите",
    "SIGNAL_VERSION_CHANGED": "Сигнал змінено", "SIGNAL_NOT_OPEN": "Сигнал не відкритий", "NO_PROPOSAL": "Немає пропозиції",
    "NO_PROPOSAL_LINES": "У пропозиції немає позицій", "MISSING_PRICE": "Бракує ціни", "MISSING_CURRENCY": "Бракує валюти",
    "MISSING_REQUIRED_TERM": "Бракує обов’язкової умови", "UNAPPROVED_TERM_REQUEST": "Несхвалений запит щодо умов",
    "OPEN_OBJECTION": "Відкрите заперечення", "PROPOSAL_NOT_APPROVED": "Пропозицію не схвалено",
    "ACCEPTANCE_SIGNAL": "Сигнал згоди", "DECLINE_SIGNAL": "Сигнал відмови",
    # Plan reasons (the part before ":"; the rest stays in the code)
    "AWAITING_CUSTOMER_REPLY": "Очікуємо відповіді клієнта", "CAMPAIGN_AWAITING_REPLY": "Кампанія очікує відповіді",
    "CAMPAIGN_SEQUENCE_COMPLETE": "Послідовність кампанії завершено", "CONVERSATION_OPERATOR_REVIEW": "Розмова на перевірці оператора",
    "CUSTOMER_DECLINED_IN_OPERATOR_STAGE": "Клієнт відмовився на етапі оператора", "CUSTOMER_WROTE_LAST": "Останнім написав клієнт",
    "ENGAGED_WITHOUT_ACTIVE_CONVERSATION": "Залучений без активної розмови", "FIRST_TOUCH_NOT_DUE": "Перший лист — ще не час",
    "FOLLOW_UP_NOT_DUE": "Нагадування — ще не час", "FOLLOW_UP_SCHEDULABLE": "Можна запланувати нагадування",
    "NO_ACTIVE_OPPORTUNITY": "Немає активної угоди", "NOTHING_PENDING": "Нічого не очікує",
    "QUALIFICATION_READY_FOR_REVIEW": "Кваліфікація готова до перевірки", "QUALIFIED_WITHOUT_OPPORTUNITY": "Кваліфіковано без угоди",
    "WAITING_FOR_PROPOSAL_DECISION": "Очікуємо рішення щодо пропозиції", "WEBSITE_DELIVERY_UNKNOWN": "Доставка на сайт невідома",
    "CAMPAIGN_MEMBER": "Учасник кампанії", "CAMPAIGN_TOUCH_DUE": "Час листа кампанії", "COMMERCIAL": "Комерційна дія",
    "DRAFT_PENDING_REVIEW": "Чернетка очікує перевірки", "FOLLOW_UP_DUE": "Час нагадування", "OPERATOR_APPROVED": "Схвалено оператором",
    # Translation
    "TRANSLATION_PENDING": "Переклад ще готується або перевіряється", "TRANSLATION_FAILED": "Переклад недоступний",
    "SEMANTIC": "Незалежна перевірка змісту не підтвердила переклад", "VERIFIER": "Збій незалежної перевірки",
    "NOT_FAITHFUL": "переклад неточний", "UNCERTAIN": "перевірка не впевнена", "INCONSISTENT": "суперечлива відповідь перевірки",
    "PROBLEMS_REPORTED": "перевірка знайшла проблеми", "MEANING": "зміст", "FACTS": "факти", "OMISSIONS": "пропуски",
    "ADDITIONS": "додане", "PRICES_AND_CONDITIONS": "ціни та умови",
    "SOURCE_TOO_LONG": "Текст задовгий для перекладу", "SOURCE_CHANGED": "Текст змінився", "SOURCE_UNAVAILABLE": "Текст недоступний",
    "LEASE_EXPIRED": "Час обробки вичерпано", "FIDELITY": "Перевірку точності перекладу не пройдено",
    "LLM_NOT_CONFIGURED": "Мовну модель не налаштовано", "FAILED": "Не вдалося",
    "RATE_LIMITED": "Перевищено ліміт запитів", "TEMPORARY_PROVIDER_ERROR": "Тимчасовий збій провайдера",
    "TIMEOUT": "Час очікування вичерпано", "NETWORK_ERROR": "Помилка мережі", "AUTH_INVALID": "Ключ API відхилено",
    "QUOTA_EXCEEDED": "Квоту вичерпано", "MODEL_NOT_FOUND": "Модель не знайдено", "BAD_REQUEST": "Некоректний запит",
    "INPUT_TOO_LARGE": "Завеликий запит", "CONTENT_BLOCKED": "Вміст заблоковано провайдером",
    "INVALID_RESPONSE": "Некоректна відповідь провайдера", "OUTPUT_TRUNCATED": "Відповідь обрізано",
    "SCHEMA_VALIDATION_FAILED": "Відповідь не відповідає схемі",
    # Fidelity checks
    "NOT_EMPTY": "порожній переклад", "LENGTH": "довжина", "TARGET_LANGUAGE": "мова перекладу", "NUMBERS": "числа",
    "CURRENCIES": "валюти", "PERCENT": "відсотки", "EMAILS": "адреси e-mail", "URLS": "посилання", "MONTHS": "місяці",
    "WEEKDAYS": "дні тижня", "NEGATIONS": "заперечення", "CONDITIONS": "умови послуг",
    "VAT_CONTRADICTION": "ПДВ: включено чи ні — суперечність", "UNRESOLVED_FINDING": "перевірка не розглянула зауваження",
    "FINDING_NOT_PRESERVED": "зауваження не підтверджено",
}

_CODE = re.compile(r"^[A-Z][A-Z0-9_]*(?::[A-Za-z0-9_.,:-]+)?$")


class Texts:
    """The operator-facing text for one operator language."""

    def __init__(self, locale: str = "en") -> None:
        if locale not in OPERATOR_LOCALES:
            raise ValueError(f"unsupported operator language {locale!r}")
        self.locale = locale
        self._catalog = UK if locale == "uk" else EN

    @property
    def translating(self) -> bool:
        """Customer text and drafts are shown with a machine translation (not in English)."""
        return self.locale != "en"

    def __call__(self, key: str, **values: object) -> str:
        text = self._catalog[key]
        return text.format(**values) if values else text

    def code(self, value: str) -> str:
        """A technical code as an operator sees it: English: the code; Ukrainian: "Назва (CODE)"
        (the name of the part before ":"; an unknown code stays as it is)."""
        if self.locale == "en":
            return value
        name = UK_CODES.get(value.split(":", 1)[0])
        return f"{name} ({value})" if name else value

    def codes(self, values: Iterable[str]) -> str:
        return ", ".join(self.code(v) for v in values)

    def choice(self, value: str) -> str:
        """A picker button (a reason): English: the code title-cased; Ukrainian: its name."""
        if self.locale == "en":
            return value.replace("_", " ").title()
        return UK_CODES.get(value, value)

    def kind(self, value: str) -> str:
        """A draft's kind in a heading ("reply", "follow up", "first touch")."""
        if value == "FIRST_TOUCH":
            return self("kind_first_touch")
        return value.lower().replace("_", " ") if self.locale == "en" else UK_CODES.get(value, value)

    def action(self, value: str) -> str:
        if self.locale == "en":
            return EN_ACTIONS.get(value, value.replace("_", " ").title())
        return UK_ACTIONS.get(value, value)

    def detail(self, value: str) -> str:
        """An escalation detail: codes are named (a "CODE:CODE" detail names each part); free text
        (an English technical note) is shown as it is."""
        if self.locale == "en" or not _CODE.match(value):
            return value
        head, _, rest = value.partition(":")
        parts = [UK_CODES.get(head, head)] + [UK_CODES.get(p, p) for p in rest.split(":") if p and p in UK_CODES]
        return f"{' — '.join(parts)} ({value})"

    def translation_failure(self, code: str) -> str:
        """Why a translation is unavailable, e.g. FIDELITY:NUMBERS,NEGATIONS or SEMANTIC:NOT_FAITHFUL:NEGATIONS."""
        if self.locale == "en":
            return code
        head, _, rest = code.partition(":")
        name = UK_CODES.get(head, head)
        checks = [UK_CODES.get(c, c) for c in re.split(r"[:,]", rest) if c]
        return f"{name}{': ' + ', '.join(checks) if checks else ''} ({code})"
