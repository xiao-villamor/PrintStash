/**
 * The most cards the Library lays out natively before it windows the grid.
 *
 * Every appended page re-lays out every native card: on a 1920px desktop the
 * long tasks grew from ~50 ms at 60 cards to ~400 ms at 120, while a windowed
 * step stayed near 50 ms. Sixty is four pages of the 15-card browse page.
 */
export const NATIVE_RENDER_LIMIT = 60;
