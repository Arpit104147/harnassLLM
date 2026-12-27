/** When the last piece of an answer came. An animation that appears right after it is new, and plays by itself. */
let arrived = 0;
export const answerArrived = () => {
  arrived = Date.now();
};
export const isNew = () => Date.now() - arrived < 3_000;
/** Stands in the place of the skills when a message is answered with an animation */
export const ANIMATION = "animation";
