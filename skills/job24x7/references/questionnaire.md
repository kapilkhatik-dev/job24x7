# Candidate questionnaire

Run `job24x7 init` once and open the private `profile.json` it reports. Fill in values you authorize the agent to use. Leave uncertain values as `null` and use country codes such as `DE`, `GB`, or `IN` for jurisdiction-specific answers.

| Question | Profile field |
|---|---|
| What name, email, phone, city, and country should employers see? Optionally enter your UTC offset for filtering. | `name`, `contact` |
| Which LinkedIn, GitHub, and portfolio links may we share? | `contact.linkedin`, `contact.github`, `contact.portfolio` |
| Which existing CV and optional cover letter may we upload? | `documents.resume`, `documents.cover_letter` |
| What roles, locations, and posting age should we look for? Which titles should we skip? | `targets` |
| What is your notice period, earliest start date, total experience, and experience by skill? | `employment` |
| Which work arrangements and relocation options do you accept? | `preferences` |
| Where can you work today, and where do you need sponsorship now or in the future? | `work_authorization`, plus exact question answers when the time frame matters |
| What salary answer should we give for this market or role? Include currency, period, and whether it is negotiable. | `compensation` or a job-specific override |
| What achievements, project examples, motivation, and travel availability should we reuse? | `question_answers` or `job_answers` |
| Which official ATS hosts may the agent submit to under standing permission? | `submission` |

Typed examples using fictional data

```json
{
  "work_authorization": {
    "DE": {"authorized": false, "requires_sponsorship": true}
  },
  "compensation": {
    "DE": {"answer": "EUR 85,000 gross annually, negotiable"}
  },
  "question_answers": {
    "Can you attend quarterly company offsites?": {"value": true, "confirmed": true},
    "Are you available to work weekends?": {"value": "No", "confirmed": true}
  },
  "job_answers": {
    "job_example": {
      "Why do you want to work here?": {"value": "Your team builds the customer-facing search product I want to work on.", "confirmed": true}
    }
  }
}
```

Merge these keys into the generated template. For selectable fields, use the exact displayed option when a typed answer is incompatible. The job override takes precedence over the reusable answer. For standing authorization, set `submission.mode` to `preauthorized` and add exact official browser hostnames to `submission.allowed_hosts`. The default is `review_each`. Leave consent, signatures, demographic data, passwords, CAPTCHA, and sign-in codes out of this profile. Relative document paths are resolved from the private directory.
