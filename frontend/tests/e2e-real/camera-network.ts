const IFA_F_TENTATIVE = 0x40;

export function cameraAddressPending(peerIndex: number, addresses: string) {
  return addresses.split("\n").some((line) => {
    const [, index, , , flags] = line.trim().split(/\s+/);
    return parseInt(index, 16) === peerIndex && (parseInt(flags, 16) & IFA_F_TENTATIVE) !== 0;
  });
}
