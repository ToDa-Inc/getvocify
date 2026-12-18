import type { Language } from './i18n';

/** The landing's Shark cards, in the card's agreed shape (side-v2 / island v2, 2026-12-17): the kind's icon, what is
 *  happening (the reading, beige), what to do (short, large) and, when opened, the words to say with another way to
 *  say them. Demo moments of the call with Marta Ruiz (Acme Logistics), written by hand, not customer conversations. */

export type CardKind = 'preguntar' | 'responder' | 'vuelta' | 'recuperar' | 'avanzar';

export interface LandingCard {
  kind: CardKind;
  /** What the buyer just said, shown above the card for context. */
  them?: string;
  /** The words in `them` that the reading is about: marked as the card comes. */
  mark?: string;
  read: string;
  direction: string;
  say: string[];
}

/** A place where a sale falls: what the buyer said, what the rep did today, and Shark's card for that moment. */
export interface FallMoment extends LandingCard {
  title: string;
  line: string;
  /** A measured figure, only where there is one with a source. */
  stat?: { value: string; text: string; source: string };
  /** What the rep answered, today, without help. */
  today: string;
}

export interface CardsCopy {
  kinds: Record<CardKind, string>;
  /** Labels of the card's own controls (icons only on screen; these are their accessible names). */
  open: string;
  close: string;
  another: string;
  hero: LandingCard;
  falls: { title: string; sub: string; client: string; rep: string; shark: string; moments: FallMoment[] };
}

export const cardsCopy: Record<Language, CardsCopy> = {
  ES: {
    kinds: { preguntar: 'Preguntar más', responder: 'Responder', vuelta: 'Darle la vuelta', recuperar: 'Recuperar algo de antes', avanzar: 'Avanzar' },
    open: 'Ver qué decir',
    close: 'Recoger',
    another: 'Otra forma',
    hero: {
      kind: 'vuelta',
      them: 'Sobre todo el precio. Es más de lo que teníamos previsto.',
      mark: 'Sobre todo el precio',
      read: 'Le frena el precio, no el producto.',
      direction: 'Llévalo a lo que les cuesta hoy.',
      say: [
        'Entiendo. ¿Lo comparamos con lo que os cuesta hoy que cada comercial actualice el CRM a mano?',
        'Tiene sentido. ¿Cuánto tiempo pierde hoy tu equipo pasando cada llamada al CRM?',
      ],
    },
    falls: {
      title: 'Dónde se cae una venta.',
      sub: 'Hoy lo ves cuando la llamada ya ha terminado. Shark te avisa en el momento.',
      client: 'Cliente',
      rep: 'Comercial, sin Shark',
      shark: 'Shark',
      moments: [
        {
          title: 'El descubrimiento se queda corto.',
          line: 'Se habla de cómo trabajan, no de lo que les cuesta.',
          stat: { value: '26%', text: 'de los compradores cree que el vendedor sabe llevar bien el descubrimiento en remoto.', source: 'RAIN Group · 528 compradores y vendedores' },
          them: 'Lo apuntan en una hoja y luego alguien lo pasa al CRM.',
          mark: 'alguien lo pasa al CRM',
          today: 'Vale, perfecto. Te enseño la plataforma.',
          kind: 'preguntar',
          read: 'Ha descrito el proceso, no lo que cuesta.',
          direction: 'Pon números al problema.',
          say: ['¿Cuántas horas a la semana se van en pasarlo al CRM, y quién las hace?'],
        },
        {
          title: 'El dolor nunca sale.',
          line: 'Sin un problema claro, no hay motivo para comprar.',
          them: 'Bueno, nos apañamos con lo que tenemos.',
          mark: 'nos apañamos',
          today: 'Genial. Te mando info y lo vemos.',
          kind: 'preguntar',
          read: '«Nos apañamos» esconde un problema.',
          direction: 'Pregunta qué les cuesta apañarse.',
          say: ['¿Qué es lo que más os cuesta de apañaros así?'],
        },
        {
          title: 'Las oportunidades pasan de largo.',
          line: 'Lo dicen de pasada y nadie lo recoge.',
          them: 'Los doce comerciales. Bueno, y soporte también llama a clientes.',
          mark: 'soporte también llama a clientes',
          today: 'Perfecto, preparo la propuesta para doce.',
          kind: 'preguntar',
          read: 'Soporte también habla con clientes.',
          direction: 'Amplía la propuesta.',
          say: ['¿Cuántas personas hay en soporte? Podemos incluirlas en la misma propuesta.'],
        },
        {
          title: 'El siguiente paso queda en el aire.',
          line: 'La llamada acaba bien y el trato se enfría.',
          them: 'Mándame una propuesta y lo vemos.',
          mark: 'Mándame una propuesta',
          today: '¡Perfecto! Te la mando hoy.',
          kind: 'avanzar',
          read: 'Sin fecha ni quién decide, la propuesta se enfría.',
          direction: 'Cierra cuándo la veis juntos.',
          say: ['Claro. ¿La repasamos juntos el jueves, con quien tenga que decidir?'],
        },
      ],
    },
  },
  EN: {
    kinds: { preguntar: 'Ask more', responder: 'Answer', vuelta: 'Turn it around', recuperar: 'Bring back something earlier', avanzar: 'Move forward' },
    open: 'See what to say',
    close: 'Collapse',
    another: 'Another way',
    hero: {
      kind: 'vuelta',
      them: 'Mainly the price. It is more than we had planned.',
      mark: 'Mainly the price',
      read: 'Price is holding her back, not the product.',
      direction: 'Take it to what it costs them today.',
      say: [
        'Understood. Shall we compare it with what it costs you today for every rep to update the CRM by hand?',
        'Makes sense. How much time does your team lose today copying every call into the CRM?',
      ],
    },
    falls: {
      title: 'Where a sale falls.',
      sub: 'Today you see it once the call is over. Shark tells you in the moment.',
      client: 'Prospect',
      rep: 'Rep, without Shark',
      shark: 'Shark',
      moments: [
        {
          title: 'Discovery stops short.',
          line: 'You talk about how they work, not what it costs them.',
          stat: { value: '26%', text: 'of buyers believe sellers are skilled at leading a thorough needs discovery virtually.', source: 'RAIN Group · 528 buyers and sellers' },
          them: 'They write it in a sheet and someone copies it into the CRM.',
          mark: 'someone copies it into the CRM',
          today: 'Great. Let me show you the platform.',
          kind: 'preguntar',
          read: 'She described the process, not what it costs.',
          direction: 'Put numbers on the problem.',
          say: ['How many hours a week go into copying it into the CRM, and who does it?'],
        },
        {
          title: 'The pain never comes out.',
          line: 'Without a clear problem, there is no reason to buy.',
          them: 'Well, we get by with what we have.',
          mark: 'we get by',
          today: "Great. I'll send you some info and we'll see.",
          kind: 'preguntar',
          read: '«We get by» hides a problem.',
          direction: 'Ask what getting by costs them.',
          say: ['What is the hardest part of getting by like that?'],
        },
        {
          title: 'Opportunities go by.',
          line: 'They mention it in passing and nobody picks it up.',
          them: 'The twelve reps. Well, support calls customers too.',
          mark: 'support calls customers too',
          today: "Perfect, I'll prepare the proposal for twelve.",
          kind: 'preguntar',
          read: 'Support also talks to customers.',
          direction: 'Widen the proposal.',
          say: ['How many people are in support? We can include them in the same proposal.'],
        },
        {
          title: 'The next step is left hanging.',
          line: 'The call ends well and the deal goes cold.',
          them: 'Send me a proposal and we will see.',
          mark: 'Send me a proposal',
          today: "Perfect! I'll send it today.",
          kind: 'avanzar',
          read: 'With no date and no decision-maker, the proposal goes cold.',
          direction: 'Agree when you review it together.',
          say: ['Sure. Shall we go through it together on Thursday, with whoever needs to decide?'],
        },
      ],
    },
  },
};
