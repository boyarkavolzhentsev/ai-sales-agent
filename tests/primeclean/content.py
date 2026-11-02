"""The test conversations, written against the FINAL PrimeClean knowledge base.

For each topic: what a customer asks in each language, what a faithful model restates it as in English
(the canonical knowledge language), the reply a well-behaved model drafts in the customer's language, and the
phrase of approved English evidence that reply rests on. Replies say no more than the evidence: no number,
price, term or promise the knowledge does not state."""

LANGUAGES = ("en", "uk", "ru", "da")

TOPICS: dict[str, dict[str, object]] = {
    "services": {
        "intent": "INFO_REQUEST", "restated": "What services do you provide?", "grounds": ("regular office cleaning",),
        "asked": {"en": "What services do you provide?", "uk": "Які послуги ви надаєте?",
                  "ru": "Какие услуги вы предоставляете?", "da": "Hvilke tjenester tilbyder I?"},
        "reply": {
            "en": "Thank you for your message. We provide regular office cleaning, general cleaning and window cleaning. We would be glad to help.",
            "uk": "Дякуємо за ваше звернення. Ми надаємо регулярне прибирання офісів, генеральне прибирання та миття вікон. Будемо раді допомогти.",
            "ru": "Спасибо за обращение. Мы предоставляем регулярную уборку офисов, генеральную уборку и мытьё окон. Будем рады помочь.",
            "da": "Tak for jeres henvendelse. Vi tilbyder fast kontorrengøring, hovedrengøring og vinduespudsning. Vi hjælper gerne.",
        },
    },
    "price": {
        "intent": "PRICING_REQUEST", "restated": "How much does cleaning cost?", "grounds": ("calculated individually",),
        "asked": {"en": "How much does cleaning cost?", "uk": "Скільки коштує прибирання?",
                  "ru": "Сколько стоит уборка?", "da": "Hvad koster rengøring?"},
        "reply": {
            "en": "Thank you for your question. The price is calculated individually, depending on the size of the premises, the cleaning frequency and any specific requirements. We would be glad to prepare an individual calculation for you.",
            "uk": "Дякуємо за запитання. Ціна розраховується індивідуально залежно від площі приміщення, частоти прибирання та особливих вимог. Ми із задоволенням підготуємо для вас індивідуальний розрахунок.",
            "ru": "Спасибо за вопрос. Цена рассчитывается индивидуально в зависимости от площади помещения, частоты уборки и особых требований. Мы с удовольствием подготовим для вас индивидуальный расчёт.",
            "da": "Tak for jeres spørgsmål. Prisen beregnes individuelt ud fra lokalernes størrelse, hvor ofte der skal gøres rent, og særlige krav. Vi laver gerne en individuel beregning til jer.",
        },
    },
    "hourly": {
        "intent": "PRICING_REQUEST", "restated": "What is your hourly cleaning rate?",
        "grounds": ("rather than from a fixed hourly rate", "calculated individually"),
        "asked": {"en": "What is your hourly cleaning rate?", "uk": "Яка ваша погодинна ставка за прибирання?",
                  "ru": "Какая у вас почасовая ставка за уборку?", "da": "Hvad er jeres timepris for rengøring?"},
        "reply": {
            "en": "Pricing is calculated individually rather than from a fixed hourly rate. It depends on the size of the premises, the cleaning frequency and any specific requirements, and we would be glad to prepare an individual calculation for you.",
            "uk": "Ціна розраховується індивідуально, а не за фіксованою погодинною ставкою. Вона залежить від площі приміщення, частоти прибирання та особливих вимог, і ми із задоволенням підготуємо для вас індивідуальний розрахунок.",
            "ru": "Цена рассчитывается индивидуально, а не по фиксированной почасовой ставке. Она зависит от площади помещения, частоты уборки и особых требований, и мы с удовольствием подготовим для вас индивидуальный расчёт.",
            "da": "Prisen beregnes individuelt og ikke ud fra en fast timepris. Den afhænger af lokalernes størrelse, hvor ofte der skal gøres rent, og særlige krav, og vi laver gerne en individuel beregning til jer.",
        },
    },
    "after_hours": {
        "intent": "INFO_REQUEST", "restated": "Can you clean after office hours?", "grounds": ("office schedule",),
        "asked": {"en": "Can you clean after office hours?", "uk": "Чи можете ви прибирати після робочого часу?",
                  "ru": "Можете ли вы убирать после рабочего времени?", "da": "Kan I gøre rent uden for arbejdstiden?"},
        "reply": {
            "en": "Yes, we can adapt the cleaning to your office schedule, including cleaning outside normal office working hours.",
            "uk": "Так, ми можемо підлаштувати прибирання під графік вашого офісу, зокрема прибирати поза звичайним робочим часом.",
            "ru": "Да, мы можем подстроить уборку под график вашего офиса, в том числе убирать вне обычного рабочего времени.",
            "da": "Ja, vi kan tilpasse rengøringen til jeres kontors skema, også uden for normal arbejdstid.",
        },
    },
    "after_six": {
        "intent": "INFO_REQUEST", "restated": "Can you clean after 18:00?", "grounds": ("office schedule",),
        "asked": {"en": "Can you clean after 18:00?", "uk": "Чи можете ви прибирати після 18:00?",
                  "ru": "Можете ли вы убирать после 18:00?", "da": "Kan I gøre rent efter kl. 18?"},
    },
    "years": {
        "intent": "INFO_REQUEST", "restated": "How many years have you been on the market?", "grounds": ("confirmed experience",),
        "asked": {"en": "How many years have you been on the market?", "uk": "Скільки років ви на ринку?",
                  "ru": "Сколько лет вы на рынке?", "da": "Hvor mange år har I været på markedet?"},
        "reply": {
            "en": "PrimeClean has confirmed experience in the Danish cleaning sector. We would be happy to tell you more about our work.",
            "uk": "PrimeClean має підтверджений досвід роботи в клінінговому секторі Данії. Із радістю розповімо більше про нашу роботу.",
            "ru": "PrimeClean имеет подтверждённый опыт работы в клининговом секторе Дании. С радостью расскажем больше о нашей работе.",
            "da": "PrimeClean har dokumenteret erfaring i den danske rengøringsbranche. Vi fortæller gerne mere om vores arbejde.",
        },
    },
    "office_quote": {
        "intent": "PRICING_REQUEST", "restated": "What would it cost?", "grounds": ("calculated individually",),
        "asked": {"en": "What would it cost?", "uk": "Скільки це коштуватиме?", "ru": "Сколько это будет стоить?", "da": "Hvad vil det koste?"},
        "message": {
            "en": "We have a 200 m² office and need cleaning three times a week. What would it cost?",
            "uk": "У нас офіс 200 м², потрібне прибирання три рази на тиждень. Скільки це коштуватиме?",
            "ru": "У нас офис 200 м², нужна уборка три раза в неделю. Сколько это будет стоить?",
            "da": "Vi har et kontor på 200 m² og har brug for rengøring tre gange om ugen. Hvad vil det koste?",
        },
    },
}

TOPICS["office_quote"]["reply"] = TOPICS["price"]["reply"]

# ---- The 13 approved objections. ``reply`` en is the canonical English rendering and uk the approved original, both
# verbatim from the knowledge base; ru and da are faithful translations a model would write. -------------------------

OBJECTIONS: dict[str, dict[str, object]] = {
    "too_expensive": {
        "restated": "Why is cleaning too expensive?", "grounds": ("Our prices reflect high European-level quality",),
        "asked": {"en": "Why is your cleaning too expensive?", "uk": "Чому ваше прибирання таке дороге?",
                  "ru": "Почему ваша уборка такая дорогая?", "da": "Hvorfor er jeres rengøring så dyr?"},
        "reply": {
            "en": "Our prices reflect high European-level quality, the use of safe professional products and the saving of your time. Let's calculate the optimal package for your budget.",
            "uk": "Наші ціни відображають високу якість європейського рівня, використання безпечних професійних засобів та економію вашого часу. Давайте розрахуємо оптимальний пакет під ваш бюджет.",
            "ru": "Наши цены отражают высокое качество европейского уровня, использование безопасных профессиональных средств и экономию вашего времени. Давайте рассчитаем оптимальный пакет под ваш бюджет.",
            "da": "Vores priser afspejler høj kvalitet på europæisk niveau, brug af sikre professionelle midler og at I sparer tid. Lad os beregne den optimale pakke til jeres budget.",
        },
    },
    "no_budget": {
        "restated": "What if we have no budget for cleaning?", "grounds": ("basic cleaning package",),
        "asked": {"en": "What if we have no budget for cleaning?", "uk": "Що робити, якщо в нас немає бюджету на прибирання?",
                  "ru": "Что делать, если у нас нет бюджета на уборку?", "da": "Hvad hvis vi ikke har budget til rengøring?"},
        "reply": {
            "en": "We understand the situation. We can offer a basic cleaning package that covers the main needs without unnecessary costs.",
            "uk": "Розуміємо ситуацію. Ми можемо запропонувати базовий пакет прибирання, який закриє основні потреби без зайвих витрат.",
            "ru": "Понимаем ситуацию. Мы можем предложить базовый пакет уборки, который закроет основные потребности без лишних затрат.",
            "da": "Vi forstår situationen. Vi kan tilbyde en basispakke med rengøring, som dækker de vigtigste behov uden unødvendige udgifter.",
        },
    },
    "not_now": {
        "restated": "Can we come back to this later, not now?", "grounds": ("Let's set a reminder",),
        "asked": {"en": "Can we come back to this later, not now?", "uk": "Можемо повернутися до цього пізніше, не зараз?",
                  "ru": "Можем вернуться к этому позже, не сейчас?", "da": "Kan vi vende tilbage til det senere, ikke nu?"},
        "reply": {
            "en": "All right, when would it be convenient for you to come back to this question? Let's set a reminder.",
            "uk": "Добре, коли вам зручно буде повернутися до цього питання? Давайте зафіксуємо нагадування.",
            "ru": "Хорошо, когда вам будет удобно вернуться к этому вопросу? Давайте зафиксируем напоминание.",
            "da": "Godt, hvornår vil det passe jer at vende tilbage til spørgsmålet? Lad os aftale en påmindelse.",
        },
    },
    "not_interested": {
        "restated": "What if we are not interested?", "grounds": ("Thank you for your openness",),
        "asked": {"en": "What if we are not interested?", "uk": "А якщо нам це не цікаво?",
                  "ru": "А если нам это не интересно?", "da": "Hvad hvis vi ikke er interesserede?"},
        "reply": {
            "en": "Thank you for your openness. If in the future you need reliable cleaning in Denmark, contact PrimeClean ApS.",
            "uk": "Дякую за відвертість. Якщо у майбутньому виникне потреба у надійному клінінгу в Данії, звертайтеся до PrimeClean ApS.",
            "ru": "Спасибо за откровенность. Если в будущем возникнет потребность в надёжном клининге в Дании, обращайтесь в PrimeClean ApS.",
            "da": "Tak for jeres ærlighed. Hvis I i fremtiden får brug for pålidelig rengøring i Danmark, så kontakt PrimeClean ApS.",
        },
    },
    "existing_supplier": {
        "restated": "We already have a supplier, why should we consider you?", "grounds": ("Are you 100% satisfied",),
        "asked": {"en": "We already have a supplier, why should we consider you?", "uk": "У нас вже є постачальник, чому нам варто розглянути вас?",
                  "ru": "У нас уже есть поставщик, почему нам стоит рассмотреть вас?", "da": "Vi har allerede en leverandør, hvorfor skulle vi overveje jer?"},
        "reply": {
            "en": "It is great that you care about cleanliness. Are you 100% satisfied with their quality and pricing policy? We can offer you an alternative calculation for comparison.",
            "uk": "Чудово, що ви дбаєте про чистоту. Чи на 100% задоволені їхньою якістю та ціновою політикою? Можемо запропонувати вам альтернативний розрахунок на випадок порівняння.",
            "ru": "Здорово, что вы заботитесь о чистоте. Вы на 100% довольны их качеством и ценовой политикой? Можем предложить вам альтернативный расчёт для сравнения.",
            "da": "Det er godt, at I går op i rengøring. Er I 100% tilfredse med deres kvalitet og prispolitik? Vi kan tilbyde jer en alternativ beregning til sammenligning.",
        },
    },
    "no_benefit": {
        "restated": "We do not see the benefit, why change?", "grounds": ("A clean environment directly affects",),
        "asked": {"en": "We do not see the benefit, why change?", "uk": "Ми не бачимо в цьому користі, навіщо щось змінювати?",
                  "ru": "Мы не видим в этом пользы, зачем что-то менять?", "da": "Vi kan ikke se fordelen, hvorfor skulle vi skifte?"},
        "reply": {
            "en": "A clean environment directly affects the team's productivity and clients' impressions. We take all the routine on ourselves.",
            "uk": "Чисте середовище напряму впливає на продуктивність команди та враження клієнтів. Ми беремо всю рутину на себе.",
            "ru": "Чистая среда напрямую влияет на продуктивность команды и впечатление клиентов. Мы берём всю рутину на себя.",
            "da": "Et rent miljø påvirker direkte holdets produktivitet og kundernes indtryk. Vi tager hele rutinen.",
        },
    },
    "no_time": {
        "restated": "We do not have time to discuss this?", "grounds": ("to save your time",),
        "asked": {"en": "We do not have time to discuss this.", "uk": "У нас немає часу це обговорювати.",
                  "ru": "У нас нет времени это обсуждать.", "da": "Vi har ikke tid til at drøfte det."},
        "reply": {
            "en": "That is exactly why we are here — to save your time. We only need 5 minutes to discuss the details.",
            "uk": "Саме тому ми тут — щоб зекономити ваш час. Нам потрібно лише 5 хвилин на обговорення деталей.",
            "ru": "Именно поэтому мы здесь — чтобы сэкономить ваше время. Нам нужно всего 5 минут, чтобы обсудить детали.",
            "da": "Det er netop derfor, vi er her — for at spare jer tid. Vi skal kun bruge 5 minutter til at drøfte detaljerne.",
        },
    },
    "send_presentation": {
        "restated": "Can you send a presentation?", "grounds": ("send short information by email",),
        "asked": {"en": "Can you send a presentation?", "uk": "Можете надіслати презентацію?",
                  "ru": "Можете прислать презентацию?", "da": "Kan I sende en præsentation?"},
        "reply": {
            "en": "Of course, I will send short information by email. When would it be convenient for you to discuss it by phone?",
            "uk": "Звісно, надішлю коротку інформацію на пошту. Коли вам буде зручно обговорити її у телефонному режимі?",
            "ru": "Конечно, пришлю краткую информацию на почту. Когда вам будет удобно обсудить её по телефону?",
            "da": "Selvfølgelig, jeg sender kort information på mail. Hvornår passer det jer at drøfte den over telefonen?",
        },
    },
    "come_back_later": {
        "restated": "Can you come back in a few months?", "grounds": ("we will gladly contact you later",),
        "asked": {"en": "Can you come back in a few months?", "uk": "Можете звернутися до нас за кілька місяців?",
                  "ru": "Можете обратиться к нам через несколько месяцев?", "da": "Kan I vende tilbage om et par måneder?"},
        "reply": {
            "en": "Understood, we will gladly contact you later. Have a good day!",
            "uk": "Зрозуміло, з радістю звернемося до вас пізніше. Гарного дня!",
            "ru": "Понятно, с радостью свяжемся с вами позже. Хорошего дня!",
            "da": "Forstået, vi kontakter jer gerne senere. Hav en god dag!",
        },
    },
    "not_responsible": {
        "restated": "This is not my responsibility, who should handle it?", "grounds": ("who in your company is best to contact",),
        "asked": {"en": "This is not my responsibility, who should handle it?", "uk": "Це не моя відповідальність, хто цим займається?",
                  "ru": "Это не моя ответственность, кто этим занимается?", "da": "Det er ikke mit ansvar, hvem skal tage sig af det?"},
        "reply": {
            "en": "Could you please tell us who in your company is best to contact about this question?",
            "uk": "Підкажіть, будь ласка, до кого краще звернутися з цього питання у вашій компанії?",
            "ru": "Подскажите, пожалуйста, к кому лучше обратиться по этому вопросу в вашей компании?",
            "da": "Vil I være søde at fortælle, hvem i jeres virksomhed det er bedst at kontakte om dette spørgsmål?",
        },
    },
    "management_approval": {
        "restated": "I need management approval first.", "grounds": ("short commercial proposal",),
        "asked": {"en": "I need management approval first.", "uk": "Мені спочатку потрібне погодження керівництва.",
                  "ru": "Мне сначала нужно согласование с руководством.", "da": "Jeg skal først have ledelsens godkendelse."},
        "reply": {
            "en": "Of course, let me prepare a short commercial proposal that you can show to your manager.",
            "uk": "Звісно, давайте я підготую коротку комерційну пропозицію, яку ви зможете показати керівнику.",
            "ru": "Конечно, давайте я подготовлю краткое коммерческое предложение, которое вы сможете показать руководителю.",
            "da": "Selvfølgelig, lad mig forberede et kort kommercielt tilbud, som I kan vise jeres leder.",
        },
    },
    "unknown_company": {
        "restated": "We do not know your company, why trust you?", "grounds": ("officially registered company in Denmark",),
        "asked": {"en": "We do not know your company, why trust you?", "uk": "Ми не знаємо вашої компанії, чому вам довіряти?",
                  "ru": "Мы не знаем вашу компанию, почему вам доверять?", "da": "Vi kender ikke jeres firma, hvorfor skulle vi stole på jer?"},
        "reply": {
            "en": "We are an officially registered company in Denmark and successfully serve business clients. We are ready to provide a trial cleaning.",
            "uk": "Ми є офіційно зареєстрованою компанією в Данії та успішно обслуговуємо бізнес-клієнтів. Готові надати пробне прибирання.",
            "ru": "Мы официально зарегистрированная компания в Дании и успешно обслуживаем бизнес-клиентов. Готовы провести пробную уборку.",
            "da": "Vi er et officielt registreret firma i Danmark og betjener erhvervskunder med succes. Vi er klar til at tilbyde en prøverengøring.",
        },
    },
    "quality_concern": {
        "restated": "We have doubts about quality.", "grounds": ("test our work on a small area",),
        "asked": {"en": "We have doubts about your quality.", "uk": "У нас є сумніви щодо вашої якості.",
                  "ru": "У нас есть сомнения в вашем качестве.", "da": "Vi er i tvivl om jeres kvalitet."},
        "reply": {
            "en": "We understand your concerns. That is exactly why we offer to test our work on a small area or to use a trial cleaning.",
            "uk": "Розуміємо ваші побоювання. Саме тому пропонуємо протестувати нашу роботу на невеликій ділянці або скористатися тестовим прибиранням.",
            "ru": "Понимаем ваши опасения. Именно поэтому предлагаем протестировать нашу работу на небольшом участке или воспользоваться пробной уборкой.",
            "da": "Vi forstår jeres bekymringer. Netop derfor tilbyder vi at teste vores arbejde på et mindre område eller at bruge en prøverengøring.",
        },
    },
}
for objection in OBJECTIONS.values():
    objection["intent"] = "OBJECTION"
TOPICS.update(OBJECTIONS)

# ---- Questions the approved knowledge does not answer: every one must escalate, in every language. -----------------

UNSUPPORTED: dict[str, dict[str, object]] = {
    "iso": {"intent": "INFO_REQUEST", "restated": "Are you ISO 9001 certified?",
            "asked": {"en": "Are you ISO 9001 certified?", "uk": "Чи маєте ви сертифікат ISO 9001?",
                      "ru": "У вас есть сертификат ISO 9001?", "da": "Er I ISO 9001-certificeret?"}},
    "insurance": {"intent": "INFO_REQUEST", "restated": "Are you insured?",
                  "asked": {"en": "Are you insured?", "uk": "Чи ви застраховані?", "ru": "У вас есть страховка?", "da": "Er I forsikret?"}},
    "cancellation": {"intent": "INFO_REQUEST", "restated": "What is your cancellation period?",
                     "asked": {"en": "What is your cancellation period?", "uk": "Який у вас термін розірвання договору?",
                               "ru": "Какой у вас срок расторжения договора?", "da": "Hvad er jeres opsigelsesfrist?"}},
    "contract_duration": {"intent": "INFO_REQUEST", "restated": "How long is the minimum contract term?",
                          "asked": {"en": "How long is the minimum contract term?", "uk": "Який мінімальний термін договору?",
                                    "ru": "Какой минимальный срок договора?", "da": "Hvor lang er den mindste kontraktperiode?"}},
    "vat": {"intent": "PRICING_REQUEST", "restated": "Do your prices include VAT?",
            "asked": {"en": "Do your prices include VAT?", "uk": "Чи включають ваші ціни ПДВ?",
                      "ru": "Включают ли ваши цены НДС?", "da": "Er jeres priser inklusive moms?"}},
    "payment_deadline": {"intent": "PRICING_REQUEST", "restated": "How many days do we have to pay the invoice?",
                         "asked": {"en": "How many days do we have to pay the invoice?", "uk": "Скільки днів у нас є на оплату рахунку?",
                                   "ru": "Сколько дней у нас есть на оплату счёта?", "da": "Hvor mange dage har vi til at betale fakturaen?"}},
}
TOPICS.update(UNSUPPORTED)

RESTATEMENT: dict[str, str] = {
    question: str(topic["restated"]) for topic in TOPICS.values() for question in topic["asked"].values()  # type: ignore[union-attr]
}
