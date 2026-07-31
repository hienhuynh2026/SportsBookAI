// WNBA team colors, sourced from ESPN's teams endpoint.
// Several abbreviations (ATL, CHI, DAL, IND, MIN, NY, PHX, POR, TOR, WSH, LA, GS)
// collide with NBA franchises but refer to different teams, so these must not be
// mixed with an NBA palette.
export const teamPrimaryColors: { [key: string]: string } = {
  ATL: '#E31837', // Dream
  CHI: '#5091CD', // Sky
  CON: '#F05023', // Sun
  DAL: '#002B5C', // Wings
  GS:  '#B38FCF', // Valkyries
  IND: '#002D62', // Fever
  LA:  '#552583', // Sparks
  LV:  '#A7A8AA', // Aces
  MIN: '#266092', // Lynx
  NY:  '#86CEBC', // Liberty
  PHX: '#3C286E', // Mercury
  POR: '#CEE5EB', // Fire
  SEA: '#2C5235', // Storm
  TOR: '#33476D', // Tempo
  WSH: '#E03A3E', // Mystics
};

export const teamSecondaryColors: { [key: string]: string } = {
  ATL: '#5091CC',
  CHI: '#FFD520',
  CON: '#0A2240',
  DAL: '#C4D600',
  GS:  '#000000',
  IND: '#E03A3E',
  LA:  '#FDB927',
  LV:  '#000000',
  MIN: '#79BC43',
  NY:  '#000000',
  PHX: '#FA4B0A',
  POR: '#000000',
  SEA: '#FEE11A',
  TOR: '#7B1B38',
  WSH: '#002B5C',
};
