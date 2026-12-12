/**
 * Links to pages for one record. The dashboard is a static export, so the id is a query parameter;
 * the API server redirects the older `/incidents/<id>` style URLs here.
 */
const enc = encodeURIComponent;

export const incidentHref = (id: string) => `/incidents/view?id=${enc(id)}`;
export const deploymentHref = (id: string) => `/deployments/view?id=${enc(id)}`;
export const postmortemHref = (id: string) => `/knowledge/view?id=${enc(id)}`;
export const projectHref = (name: string) => `/projects/view?name=${enc(name)}`;
