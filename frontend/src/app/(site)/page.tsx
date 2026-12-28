import Link from "next/link";
import ChatMock from "@/components/site/ChatMock";
import ChatCtas, { WhatsAppButton } from "@/components/site/ChatCtas";
import CtaPanel from "@/components/site/CtaPanel";
import { CONTACT_EMAIL, SITE_URL, ZER0_URL } from "@/content/site";
import { pageMetadata } from "@/lib/seo";

export const metadata = pageMetadata({
  path: "/",
  title: "chatbot0, the AI chat agent for business websites and WhatsApp",
  description:
    "chatbot0 sits on your website and your WhatsApp number, answers customers, captures leads and hands you the warm conversation. " +
    "We build custom agents for your business and offer AI consulting. Talk to us on the site or on WhatsApp. By smallTech.",
});

const JSON_LD = {
  "@context": "https://schema.org",
  "@type": "SoftwareApplication",
  name: "chatbot0",
  applicationCategory: "BusinessApplication",
  operatingSystem: "Web Browser",
  url: `${SITE_URL}/`,
  description:
    "An AI chat agent for business websites and WhatsApp: answers customers, captures leads and hands over the warm conversation. No code required.",
  author: {
    "@type": "Organization",
    name: "smallTech",
    url: "https://smalltech.in",
    contactPoint: { "@type": "ContactPoint", email: CONTACT_EMAIL, contactType: "customer support" },
  },
};

const FEED = [
  ["Alex Rivera", "alex@rivera.example"],
  ["Sarah Chen", "s.chen@dev.example"],
  ["Marcus Wright", "m.wright@xyz.example"],
  ["Elena Rossi", "elena@rossi.example"],
] as const;

const HOW = [
  ["01", "Answers visitors", "Responds instantly to questions about your products, services and FAQs, in plain, human language."],
  ["02", "Captures leads", "Asks the right questions and captures contact details straight into your lead dashboard, while you sleep."],
  ["03", "Hands over the warm conversation", "When a visitor is ready to buy, you pick it up with the whole conversation in hand."],
] as const;

const WHATSAPP = [
  ["Same agent, on your WhatsApp number", "Your WhatsApp Business number answers with the same knowledge, lead capture and Slack summaries as your website chat. Every WhatsApp lead comes with a phone number."],
  ["One inbox, with human takeover", "See every WhatsApp chat and the bot's replies with delivery status. Take any chat over and answer as a person, from your laptop or your phone."],
  ["Follow up with approved templates", "Outside WhatsApp's 24-hour window, send a Meta-approved template. When the customer replies, the agent already has the context."],
] as const;

export default function Page() {
  return (
    <>
      <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: JSON.stringify(JSON_LD) }} />
      <section className="pub-hero">
        <div className="pub-wrap pub-hero__grid">
          <div className="pub-hero__copy">
            <p className="pub-label">chatbot0 by Zer0</p>
            <h1 className="pub-title">
              The AI chat agent for your website and WhatsApp, built for the <span className="pub-accent">agentic age.</span>
            </h1>
            <p className="pub-lead">
              Contact forms lose customers. chatbot0 sits on your site and your WhatsApp number, answers customers&apos;
              questions, captures their details and hands you the warm conversation. You make the calls.
            </p>
            <div className="pub-actions">
              <ChatCtas />
            </div>
            <ul className="pub-pills" aria-label="Highlights">
              <li>Custom-built for your business</li>
              <li>Live in under 5 minutes</li>
              <li>No code</li>
            </ul>
          </div>
          <ChatMock
            url="yourbusiness.com"
            messages={[
              { from: "visitor", text: "In how many days can I expect the shipment for my order?" },
              {
                from: "agent",
                text: "You should receive your order within 5–7 business days. Can I take your email so we can send you the tracking link?",
              },
              { from: "visitor", text: "Sure, it's priya@example.com. And what is your return policy?" },
            ]}
            lead="New lead captured · sent to your dashboard"
          />
        </div>
      </section>

      <section className="pub-section" id="how">
        <div className="pub-wrap">
          <div className="pub-section__head">
            <p className="pub-label">How it works</p>
            <h2 className="pub-heading">From a static page to a conversation that sells, in minutes.</h2>
            <p className="pub-body">
              chatbot0 works the front of your funnel around the clock, so the conversations that reach you are the ones
              worth having.
            </p>
          </div>
          <div className="pub-cards pub-cards--3">
            {HOW.map(([num, title, body]) => (
              <article key={num} className="pub-card">
                <p className="pub-card__num">{num}</p>
                <h3 className="pub-subheading">{title}</h3>
                <p className="pub-body">{body}</p>
              </article>
            ))}
          </div>
        </div>
      </section>

      <section className="pub-section" id="whatsapp">
        <div className="pub-wrap">
          <div className="pub-section__head">
            <p className="pub-label">Also on WhatsApp</p>
            <h2 className="pub-heading">Answer customers where they already are.</h2>
            <p className="pub-body">
              Many customers would rather message you on WhatsApp than fill in a form. chatbot0 answers there too, through
              the official WhatsApp Business Platform, and we connect your number for you.
            </p>
          </div>
          <div className="pub-cards pub-cards--3">
            {WHATSAPP.map(([title, body]) => (
              <article key={title} className="pub-card">
                <h3 className="pub-subheading">{title}</h3>
                <p className="pub-body">{body}</p>
              </article>
            ))}
          </div>
          <div className="pub-actions">
            <WhatsAppButton className="pub-btn pub-btn--primary" />
          </div>
        </div>
      </section>

      <section className="pub-section pub-section--tight">
        <div className="pub-wrap">
          <div className="pub-panel">
            <div className="pub-panel__grid">
              <div>
                <p className="pub-label pub-label--gold">Getting started</p>
                <h2 className="pub-heading pub-heading--on-ink">Live on your site in three steps.</h2>
                <ol className="pub-steps">
                  <li>
                    <span>1</span>
                    <div>
                      <strong>Tell us about your business.</strong> Chat with us on the site or on WhatsApp.
                    </div>
                  </li>
                  <li>
                    <span>2</span>
                    <div>
                      <strong>We set it up.</strong> One line of code puts it on any website.
                    </div>
                  </li>
                  <li>
                    <span>3</span>
                    <div>
                      <strong>Watch the leads arrive.</strong> Every one lands in the built-in dashboard.
                    </div>
                  </li>
                </ol>
                <div className="pub-actions pub-actions--flush">
                  <ChatCtas onInk />
                </div>
              </div>
              <div className="pub-feed" aria-label="Example lead dashboard">
                <p className="pub-feed__title">Example: your lead dashboard</p>
                <ul>
                  {FEED.map(([name, mail]) => (
                    <li key={name}>
                      <span className="pub-feed__name">{name}</span>
                      <span className="pub-feed__mail">{mail}</span>
                      <span className="pub-feed__tag">New</span>
                    </li>
                  ))}
                </ul>
              </div>
            </div>
          </div>
        </div>
      </section>

      <section className="pub-section">
        <div className="pub-wrap pub-split">
          <div>
            <p className="pub-label">Why businesses use it</p>
            <h2 className="pub-heading">An AI front desk, built around your business.</h2>
            <p className="pub-body">
              chatbot0 is an embeddable AI chat agent for any business with a website. Enterprise chatbots take months of
              setup. chatbot0 goes live on your website in minutes, with no code.
            </p>
            <p className="pub-body">
              It learns your products, services and FAQs, answers customer questions and captures leads 24 hours a day, 7
              days a week, even when your team is offline.
            </p>
            <p className="pub-body">
              From e-commerce to real estate, healthcare and education (
              <Link className="pub-link" href="/industries/">
                see industries
              </Link>
              ), it gives your visitors a premium experience without an enterprise budget. We build custom agents and offer AI consulting, so you get the
              setup that fits how you work.
            </p>
          </div>
          <div className="pub-stats">
            <div className="pub-stat">
              <p className="pub-stat__value">&lt; 5 min</p>
              <p className="pub-label">Setup time</p>
              <p className="pub-caption">Paste one line of code and you&apos;re live on any website.</p>
            </div>
            <div className="pub-stat">
              <p className="pub-stat__value">Any</p>
              <p className="pub-label">Industry</p>
              <p className="pub-caption">From retail to healthcare, it learns your business.</p>
            </div>
            <div className="pub-stat">
              <p className="pub-stat__value">Custom</p>
              <p className="pub-label">Built for you</p>
              <p className="pub-caption">Custom agents and AI consulting. Pricing on request.</p>
            </div>
            <div className="pub-stat">
              <p className="pub-stat__value">24/7</p>
              <p className="pub-label">Always on</p>
              <p className="pub-caption">Nights, weekends and holidays.</p>
            </div>
          </div>
        </div>
      </section>

      <section className="pub-section" id="zer0">
        <div className="pub-wrap">
          <div className="pub-suite">
            <div>
              <p className="pub-label">Part of the Zer0 suite</p>
              <h2 className="pub-heading">AI for Everyone: agentic AI, put to work.</h2>
              <p className="pub-body">
                chatbot0 is one of the Zer0 agents from smallTech. Agents do the repetitive steps, people make the calls,
                and every business gets the AI tools enterprises use, simply.
              </p>
            </div>
            <div className="pub-actions pub-actions--flush">
              <a className="pub-btn pub-btn--secondary" href={ZER0_URL}>
                Explore Zer0
              </a>
            </div>
          </div>
        </div>
      </section>

      <CtaPanel heading="Put chatbot0 on your website today.">
        Chat with us here, or message us on WhatsApp. Live on your site in minutes.
      </CtaPanel>
    </>
  );
}
