## The O6 fTPM stack, appended to ArmVirtQemuFvMain.fdf.inc ([FV.FvMain]).
!ifndef NO_TA
  FILE FREEFORM = BC50D971-D4C9-42C4-82CB-343FB7F37896 {
    SECTION RAW = tests/fTPM.bin
  }
!endif
  INF Platform/CIX/Sky1/Drivers/FTPMDxe/FTPMProtocol.inf
  INF SecurityPkg/Tcg/Tcg2Dxe/Tcg2Dxe.inf
  INF Platform/CIX/Sky1/Drivers/FirmwareMeasureDxe/FirmwareMeasureDxe.inf
