#pragma once

#include "CoreMinimal.h"
#include "Kismet/BlueprintFunctionLibrary.h"
#include "CGToolsAssetBridgeLibrary.generated.h"

/**
 * Small native bridge used by AssetsManagerForUE.
 * Package copying and UI stay in Python; viewport hit testing and actor creation
 * remain in Unreal's native editor layer.
 */
UCLASS(meta = (ScriptName = "CGToolsAssetBridgeLibrary"))
class CGTOOLSASSETBRIDGE_API UCGToolsAssetBridgeLibrary : public UBlueprintFunctionLibrary
{
    GENERATED_BODY()

public:
    /** Deliver external FBX files to the Content Browser widget under the release
     * position. Empty string means handled (not import completed); otherwise error. */
    UFUNCTION(BlueprintCallable, Category = "CGTools|AssetBridge")
    static FString DropFbxFilesAtScreenPosition(
        const TArray<FString>& FilePaths, int32 ScreenX, int32 ScreenY);

    UFUNCTION(BlueprintPure, Category = "CGTools|AssetBridge")
    static FString GetBridgeVersion();

    UFUNCTION(BlueprintCallable, Category = "CGTools|AssetBridge")
    static bool CanPlaceAssetAtCursor(const FString& ObjectPath, FString& OutError);

    UFUNCTION(BlueprintCallable, Category = "CGTools|AssetBridge")
    static bool PlaceAssetAtCursor(const FString& ObjectPath, FString& OutError);

    /** Read the embedded thumbnail from an external .uasset and export it as PNG. */
    UFUNCTION(BlueprintCallable, Category = "CGTools|AssetBridge")
    static bool ExportExternalAssetThumbnail(
        const FString& AssetFilePath,
        const FString& OutputPngPath,
        FString& OutError);

    /** Worker-only: embedded thumbnail, then Niagara/Cascade preview texture.
     * Empty string means success. NO_THUMBNAIL| means a genuine missing image.
     * External packages are loaded only in a separate unattended thumbnail worker.
     */
    UFUNCTION(BlueprintCallable, Category = "CGTools|AssetBridge")
    static FString ExportExternalVfxThumbnail(
        const FString& AssetFilePath,
        const FString& SourceContentRoot,
        const FString& OutputPngPath);

    /** Return the top-level AssetClassPath asset name for each external package. */
    UFUNCTION(BlueprintCallable, Category = "CGTools|AssetBridge")
    static bool GetExternalAssetClassNames(
        const TArray<FString>& AssetFilePaths,
        const FString& SourceContentRoot,
        TArray<FString>& OutClassNames,
        FString& OutError);

    /** Resolve the selected external package and its recursive package dependencies. */
    UFUNCTION(BlueprintCallable, Category = "CGTools|AssetBridge")
    static bool ResolveExternalAssetDependencies(
        const FString& AssetFilePath,
        const FString& SourceContentRoot,
        TArray<FString>& OutPackageFiles,
        TArray<FString>& OutMissingPackages,
        FString& OutError);

    /** Worker-only batch closure. Reads package metadata without loading source UObjects.
     * Missing source /Game and external engine/plugin/script packages must be checked
     * in the actual destination editor, rather than the isolated worker project.
     */
    UFUNCTION(BlueprintCallable, Category = "CGTools|AssetBridge")
    static void ResolveExternalCategoryDependencies(
        const TArray<FString>& AssetFilePaths,
        const FString& SourceContentRoot,
        TArray<FString>& OutPackageFiles,
        TArray<FString>& OutRequiredPackages,
        FString& OutError);

    /** Read-only check against the actual editor's mounted content and loaded modules. */
    UFUNCTION(BlueprintCallable, Category = "CGTools|AssetBridge")
    static TArray<FString> FindUnavailableDependencyPackages(
        const TArray<FString>& PackageNames);

    /** Place using the exact Qt mouse-release position in virtual-desktop coordinates. */
    UFUNCTION(BlueprintCallable, Category = "CGTools|AssetBridge")
    static bool PlaceAssetAtScreenPosition(
        const FString& ObjectPath,
        int32 ScreenX,
        int32 ScreenY,
        FString& OutError);
};
