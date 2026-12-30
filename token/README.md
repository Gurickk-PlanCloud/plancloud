# Token

Token is a friendly AI chatbot made by Gurickk from PlanCloud.

**Hi Mate! I'm Token**

- Silver coin PlanCloud logo first screen
- Starter buttons: short story, who are you, new app idea, explain a token
- Guest use straight away — no sign-in, no face or fingerprint collection
- Light and dark mode, big buttons for tablet and phone
- **Make your own Tokens**: name, emoji, colour, shape (coin/circle, square, star, heart, hexagon), face style, greeting and personality/instructions; templates (Story Token, App Idea Token, Homework Helper Token); edit/delete; saved in browser localStorage, no sign-in

## Run / deploy

Cloudflare Worker with Workers AI free tier.

Model: `@cf/ibm-granite/granite-4.0-h-micro`

```sh
npx wrangler deploy
```

Live: https://token.plancloud.workers.dev
