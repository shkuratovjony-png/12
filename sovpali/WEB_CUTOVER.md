# Sovpali independent website transition — staging only

Use the existing domain, server and PostgreSQL. Candidate route: https://digital-skill.ru/s/web . No live deployment is configured by this branch. Existing /s/app Mini App and existing bot remain untouched.

The opt-in flag SOVPALI_WEB_MAIN_ENABLED=1 exposes the ordinary site entry. Configure the same bot's Client ID and Client Secret securely, after registering https://digital-skill.ru and https://digital-skill.ru/s/web/auth/callback in BotFather Login Widget. No credentials in GitHub files. OIDC uses PKCE, one-time state and verified JWTs; browser sessions are distinct from the Mini App header. Existing account lookup and onboarding retain the same tg_id, PostgreSQL and profile/matching implementation.

This stage deliberately blocks purchases and paid/legacy contact request routes in the new browser mode. It is not a production commerce cutover. Complete independent web checkout with signed Ozon callbacks and returning-order verification, opt-in bot notifications with ordinary website links, website-based referrals and non-Telegram account recovery. Test registration, account restoration, photos, matchmaking, purchases, incoming consent and notification opt-out end to end before changing the main bot menu or disabling the old Mini App. Preserve all data and entitlements. Do not copy pilot data into production.
