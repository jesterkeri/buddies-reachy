import { createWalletClient, custom } from 'viem';

declare global {
  interface Window {
    ethereum?: any;
  }
}

export async function connectAndSign(messageBuilder: (address: string, chainId: number) => string) {
  if (!window.ethereum) throw new Error('No injected EVM wallet found');
  const client = createWalletClient({ transport: custom(window.ethereum) });
  const [address] = await client.requestAddresses();
  const chainHex = await window.ethereum.request({ method: 'eth_chainId' });
  const chainId = Number.parseInt(chainHex, 16);
  const message = messageBuilder(address, chainId);
  const signature = await client.signMessage({ account: address, message });
  return { address, chainId, message, signature };
}
