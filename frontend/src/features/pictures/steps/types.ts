/** One moment of a picture: what it shows, and one sentence that says what happened. */
export type Step<T> = T & { say: string };
