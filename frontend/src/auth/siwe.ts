export interface SiweFields {
  domain: string;
  address: string;
  uri: string;
  chainId: number;
  nonce: string;
}

export function buildSiweMessage(fields: SiweFields): string {
  const issuedAt = new Date().toISOString();
  return `${fields.domain} wants you to sign in with your Ethereum account:
${fields.address}

Sign in to your local Buddies developer companion.

URI: ${fields.uri}
Version: 1
Chain ID: ${fields.chainId}
Nonce: ${fields.nonce}
Issued At: ${issuedAt}`;
}
